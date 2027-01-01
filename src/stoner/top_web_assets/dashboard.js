"use strict";

const labels = {
  ko: {
    views: ["할 일", "세션", "내 응답", "작업", "이벤트", "메시지", "메모", "설정", "문서", "리포트", "할 일"],
    navigation: "현황 화면", search: "현재 목록 검색", filter: "필터", all: "전체",
    taskStates: "할 일 상태", taskTag: "태그", allTags: "모든 태그",
    stateLabels: {"": "전체", working: "진행 중", "waiting-user": "내 답 필요", quiet: "⚠ 소식 없음", idle: "멈춤", review: "리뷰",
      "waiting-session": "세션 대기", "to-review": "검토·머지 대기", backlog: "백로그", "owner-ended": "세션 종료", done: "완료", failed: "실패", declined: "거절"},
    audience: "메시지 대상", everyone: "모든 대상", user: "사용자", agent: "에이전트",
    delivery: "전달 상태", everyStatus: "모든 상태", stone: "돌멩이 터뜨리기", references: "관련 링크",
    count: (visible, total) => `${visible} / ${total}개 표시`,
    docCount: total => `문서 ${total}개`, itemCount: total => `${total}개`, changedCount: n => `바꾼 값 ${n}`,
    expandAll: "모두 펼치기", collapseAll: "모두 접기",
    loading: "연결 중…", live: "갱신 중", clearFilters: "검색어와 거르기 지우기",
    noMatch: ["조건에 맞는 것이 없습니다", "검색어나 거르기를 바꿔 보세요."],
    emptyViews: {
      tasks: ["열린 할 일이 없습니다", "디스패처(일을 받아 알맞은 세션에 나눠 주는 세션)나 다른 세션에 일을 맡기면 누가 하고 있고 어디까지 됐는지 여기에 나옵니다."],
      sessions: ["켜진 세션이 없습니다", "터미널에서 claude 나 codex 를 켜면 여기에 나옵니다. 켰는데 안 보이면 stoner doctor 로 설치를 확인하세요."],
      responses: ["답을 기다리는 질문이 없습니다", "작업자가 묻거나 허락을 기다리면 여기에 나옵니다."],
      onlyDispatcher: ["디스패처 말고 켜진 세션이 없습니다", "디스패처에게 일을 맡기거나 터미널에서 claude 나 codex 를 켜면 여기에 나옵니다."],
      work: ["최근 7일 동안 따로 만든 worktree 에서 한 작업이 없습니다", "세션이 worktree 에서 일하면 티켓과 브랜치별로 여기에 모입니다."],
      events: ["아직 일어난 일이 없습니다", "세션 시작과 끝, 메시지, PR 같은 기록이 시간 순서로 쌓입니다."],
      messages: ["주고받은 메시지가 없습니다", "나와 작업자, 작업자끼리 보낸 메시지가 여기에 쌓입니다."],
      memos: ["메모가 없습니다", "나중에 볼 일이나 미리 허락한 범위를 적어 두면 여기에 나옵니다."],
      docs: ["읽을 문서가 없습니다", "stoner 설명서가 여기에 나옵니다."]
    },
    close: "상세 닫기",
    auth: "이 브라우저는 아직 이 대시보드에 연결되지 않았습니다. 터미널에 나온 전체 주소를 한 번 열어 주세요.",
    offline: "로컬 서버에 연결할 수 없음. 서버를 다시 띄웠다면 새 주소를 열어 주세요.",
    replaced: "stoner가 업데이트되어 이 화면은 더 이상 갱신되지 않습니다. 새로 열린 창을 쓰세요.",
    replacedDraft: "stoner가 업데이트됐습니다. 쓰던 글은 여기서 보낼 수 있습니다. 보낸 뒤에는 새로 열린 창을 쓰세요.",
    lost: "연결 끊김",
    gone: "stoner 웹에 연결할 수 없습니다. 터미널에서 stoner top을 실행하면 새 창이 열립니다.",
    goneDraft: "여기서는 더 이상 보낼 수 없습니다. 쓰던 글을 복사해 두세요.",
    reconnect: "다른 브라우저는 새 창의 더보기 → 다른 브라우저 연결에서 다시 연결합니다.",
    missing: "Stoner DB 없음. DB가 생기면 자동으로 다시 조회.",
    schema: "현재 Stoner와 DB 스키마가 맞지 않음.",
    unavailable: "갱신 실패. 이전 화면 표시 중.", noData: "조회 실패. 다시 연결 중.",
    outside: "현재 목록에 해당 항목이 없음.", edit: "편집", newMemo: "메모 작성", compose: "메시지 전송", askKinds: {permission: "권한 확인 기다림", choice: "보기 선택 기다림", question: "글 답 기다림", reply: "회신 기다림", action: "내 액션 필요 — 해야 할 일", run: "실행 승인 기다림"},
    reviewScope: "반복 허용 범위 보기", grantScope: "같은 조회만 허용",
    scopeHint: "이 작업에서 위 폴더와 명령이 같을 때만 이번을 포함해 최대 3회, 15분 동안 허용합니다. 언제든 철회할 수 있습니다.",
    recommend: "추천", expiresAt: "응답 기한", permissionTitle: "권한 요청", commandToRun: "실행할 명령", cancelTurn: "거부하고 작업 중단",
    askNotes: {cut: "명령이 너무 길어 끝까지 보여 줄 수 없습니다. 그 세션의 탭에서 확인하고 답하세요.", connect: "이 브라우저는 연결되지 않아 답할 수 없습니다. 처음 열린 브라우저의 더보기 → 다른 브라우저 연결을 쓰세요. 그 창이 없으면 터미널에서 stoner top --web-stop 뒤 stoner top 을 실행하세요.", tab: "탭 확인창 대기 — 아래 '탭 화면 보기' 로 그 탭 화면을 보고 답하세요", tabMany: "이 탭에 확인창이 더 있을 수 있음 — 아래 '탭 화면 보기' 로 지금 뜬 명령을 확인하고 답하세요", codex: "화면을 확인한 뒤 아래 버튼으로 선택하세요.", reply: "답변을 기다리고 있습니다.",
      replyMissing: "원래 질문을 찾을 수 없습니다. 대화 열기에서 확인하세요.",
      action: "답할 질문은 없음 — 위 일을 하고 나면 메시지로 알려 주세요", actionMissing: "답할 질문도, 적어 둔 할 일도 없음 — 맡은 세션에 메시지로 무엇이 필요한지 물어보세요",
      run: "실행 승인 대화에서 같은 번호의 글을 찾아 승인하거나 거부하세요. 웹에서는 승인할 수 없습니다.",
      runHere: "내용을 열어 보고 거부할 수 있습니다. 승인은 실행 승인 대화에서 같은 번호의 글로 합니다. Top 승인을 켰으면 내용 아래에 승인 버튼이 나옵니다."},
    runApprove: "실행 승인", runApproveSure: "한 번 더 눌러 실행", runApproveHint: {
      button: "누르면 위 파일이 바로 실행됩니다. 승인되면 실행 승인 대화에도 알립니다.",
      auth: "누르면 이 stoner 가 도는 Mac 화면에 인증 창이 뜹니다. 번호와 sha256 이 같은지 보고 지문이나 암호로 확인하세요."},
    runApproveCaution: "설명과 등록한 쪽은 확인되지 않은 글입니다. 실행되는 것은 아래 파일 내용입니다.",
    runShow: "내용 보기", runDeny: "실행 거부", runDenySure: "한 번 더 눌러 거부",
    runCaution: "기록과 지금 파일을 읽은 것이라 승인 근거가 아닙니다. 승인할 때는 승인 대화의 글을 보세요.",
    runFacts: {summary: "등록한 쪽의 설명 (확인 안 됨)", path: "파일", sha256: "sha256", who: "등록한 쪽 (스스로 적은 값)", created: "등록", expires: "만료"},
    runContent: lines => `파일 내용 · ${lines}줄 · 등록 때와 같음`,
    runMasked: n => `⚠ 아래 내용에서 ${n}줄을 가렸습니다. 가린 곳에 명령이 있을 수 있으니, 원문은 실행 승인 대화에서 보고 승인하세요.`, runClosed: "이미 끝난 요청입니다.",
    askReissued: (since, tokens) => `버튼 시간이 지나 다시 연 창 — 처음 ${since}${tokens ? ` · 이전 token ${tokens}` : ""}`,
    askMany: "이 탭에 확인창이 더 있을 수 있음. 답하기 전에 탭에서 명령을 확인하세요.",
    askUnknown: "❔ 종류를 알아보지 못함: 명령을 읽고 눌러 주세요", responseClosed: "질문이 끝나 목록으로 돌아왔습니다", askElsewhere: "이 화면은 보기 전용 (stoner top --read-only)", allow: "허용", deny: "거부", denyWhy: "거부하는 까닭 (선택)", typeAllow: "'허용' 입력",
    askDangerSeen: kind => `⚠ 위험 확인 (${kind})`,
    askMasked: runs => "비밀값 같은 부분을 가렸습니다. " + (runs === "runs" ? "가린 곳 안에서도 명령이 실행될 수 있습니다. 그 세션의 탭에서 전체 명령을 확인한 뒤 '허용'을 입력하세요." : "명령을 확인하고 '허용'을 입력하세요."),
    askType: "허용하려면 '허용'을 입력하세요. 거부는 바로 됩니다.", answerMissed: "전하지 못했습니다. 작업자는 아직 기다립니다.", answerUnsure: "전해졌는지 알 수 없습니다. 탭 화면에서 확인하세요.", saidBefore: "작업자가 묻기 전에 한 말", runsIn: "실행 폴더", messageHidden: "이 메시지의 글은 여기서 볼 수 없습니다. 이 컴퓨터의 세션이 보낸 것으로 확인된 글만 보입니다.", operatorRequired: "연결되지 않은 브라우저에서는 할 수 없습니다. 처음 열린 브라우저의 더보기 → 다른 브라우저 연결을 쓰세요.", confirmDanger: "'허용' 을 입력해야 함", permissionAtTerminal: "권한은 채널 버튼이나 컴퓨터에서만 답함",
    openChat: "대화 열기", original: "배경과 원문 보기", decisions: n => `결정할 사항 ${n}개`, answer: "답변 보내기", showScreen: "🖥 탭 화면 보기", focusSession: "⇥ 세션 탭으로 이동", focusFailed: "이동 실패", refreshScreen: "↻ 새로 읽기", protectedSession: "dispatcher·보호 중인 세션 탭에는 웹으로 키를 넣지 않음",
    screenChanged: "화면이 바뀜 — 새 화면을 확인하고 다시 누르세요", noTerminal: "이 작업자의 탭을 찾지 못해 화면을 볼 수 없습니다. 메시지는 보낼 수 있습니다. 떠 있는 확인창에는 컴퓨터에서 그 탭을 열어 답하세요.", keyFailed: "키 입력 실패", noOwner: "맡은 세션 없음", ownerEnded: "맡은 세션 끝남",
    cancel: "취소", save: "저장", send: "보내기", nextStep: "다음 단계", subject: "제목", body: "내용", recipient: "받는 세션",
    saving: "저장 중…", stored: "저장됨", sent: "메시지를 보냈습니다.",
    selectSession: "세션 이름, 에이전트 또는 ID 검색", noSessions: "보낼 수 있는 세션이 없음.", noSessionMatch: "일치하는 세션 없음",
    editTags: "태그 편집", addTag: "붙일 태그 검색", removeTag: name => `#${name} 제거`, noTags: "붙은 태그 없음",
    newTag: name => `#${name} 등록하고 추가`, newTagDescription: name => `#${name} 설명`,
    tagDefinition: "새 태그 이름과 설명을 확인해 주세요.",
    editJson: "JSON 편집", jsonHint: "화면에서 고칠 수 있는 키만. 하나라도 틀리면 아무것도 저장 안 함.",
    invalidJson: "JSON 객체({\"키\": \"값\"})로 입력해 주세요. 값은 모두 문자열.",
    readOnlySetting: "여기서 고칠 수 없는 키 (터미널에서 바꿔야 함)", invalidSetting: "값이 맞지 않는 키",
    editTaskState: "상태 변경", taskState: "상태", waitingDetails: "대기 대상 또는 이유",
    taskDetailTags: "태그", taskDone: "완료 처리", flow: "흐름 (요청 → 배정 → 회신)", thisMessage: "지금 보는 메시지", lastActivity: "마지막 활동",
    waitingNoteHint: "예: Dispatcher 세션의 검토 결과 대기", waitingNote: text => `대기 설명: ${text}`,
    noWaitingNote: "대기 대상 미기록",
    availableTags: "추가할 수 있는 태그", noTagMatch: "일치하는 태그 없음",
    recommendedSessions: "추천 세션", recentActivity: "최근 활동 순", searchResults: "검색 결과",
    invalid: "입력값을 확인해 주세요.", decideInPrompt: "보내지 않았습니다. 허용과 거부는 메시지가 아니라 확인창에서 답하세요.",
    maybeDecision: "아직 보내지 않았습니다. 허용이나 거부라면 확인창에서 답하세요. 작업자에게 할 말이면 한 번 더 보내세요.",
    promptClosed: "확인창이 닫혀 보내지 않았습니다. 다시 보내면 메시지로 갑니다.", conflict: "다른 곳에서 수정된 항목. 닫은 뒤 다시 열어 주세요.",
    missingRow: "해당 항목을 찾을 수 없음.", protected: "보호된 항목은 웹에서 편집할 수 없음.",
    writeDenied: "서버에 DB 쓰기 권한이 없어 저장하지 못함.",
    writeBusy: "DB를 다른 작업에서 사용 중. 잠시 후 다시 시도해 주세요.",
    saveFailed: "저장하지 못함. 입력 내용은 그대로 유지됨.",
    readonly: "읽기 전용 화면임. 쓰기 모드에서 다시 시도해 주세요.",
    origin: "현재 서버 주소에서 화면을 다시 열고 시도해 주세요.",
    moreWorktrees: n => `+${n}곳`,
    sessionRole: "역할", dispatcherRole: "디스패처", sessionTags: "태그",
    resultLeft: "남음", resultDone: "끝남", noResults: "핵심 결과가 아직 없습니다.",
    goals: "목표", goalLead: "목표 담당", goalWorker: "작업자", otherSessions: "일반 세션",
    keyResults: "핵심 결과", goalDue: "기한", overdue: days => `${days}일 지남`, offlineLead: "목표 담당 미접속", noLead: "목표 담당 미배정",
    goalActivity: g => `열린 할 일 ${g.open_tasks} · 진행 중 ${g.working_tasks} · 접속 작업자 ${g.workers.length}`,
    workedTrees: "작업한 경로", otherRepo: "저장소 미분류",
    moreWorkedTrees: n => `작업한 곳 ${n}개 더 보기`, lookedTrees: n => `참고한 곳 ${n}개`,
    weeklyTitle: "주간 리포트", weeklySummary: "요약 포함", weeklyPublish: "리포트 발행",
    weeklyGenerating: "주간 리포트 생성 중. 다른 탭에서 계속 작업할 수 있음.",
    weeklyPublished: "주간 리포트 발행 완료.", weeklyHistory: "주간 발행 이력", weeklyEmpty: "발행된 리포트 없음.",
    weeklyDetails: "상세보기", weeklyOlder: "이전 발행 {n}건", weeklyEarlier: "이전 발행",
    weeklyOpen: "리포트 열기 (HTML)", weeklyClose: "알림 닫기", weeklyThisWeek: "이번 주", reportNow: "현황", reportPublishGroup: "발행",
    weeklyLastWeek: "지난 주", weeklyPick: "주 고르기", weeklyPickInvalid: "고를 주에 든 날짜를 고르세요.",
    weeklyPeriod: "앞날이나 1년보다 먼 주는 고를 수 없음.",
    reportSummaryFailed: "요약 생성에 실패해 요약 없이 발행함.",
    reportSummaryUnapproved: "터미널에서 요약 명령을 먼저 승인해 주세요.",
    reportNoSummaryCommand: "설정된 요약 명령이 없음.", reportSaveFailed: "HTML 리포트 저장에 실패함.",
    reportGenerateFailed: "주간 리포트 생성에 실패함.", reportBusy: "이미 리포트를 처리 중임.", reportDisabled: "리포트 기능이 꺼져 있음.",
    receiptTitle: "작업 영수증", receiptPeriod: "기간", receiptRecent: "최근 30일", receiptCustom: "직접 입력",
    receiptFrom: "첫날", receiptTo: "마지막 날", receiptSummary: "요약 포함",
    receiptShort: "자주 쓴 짧은 프롬프트 표시 (원문이 찍힘)", receiptPublish: "영수증 발행",
    receiptGenerating: "작업 영수증 생성 중. 대화 기록을 읽느라 시간이 걸릴 수 있음.", receiptPublished: "작업 영수증 발행 완료.",
    receiptOpen: "영수증 열기 (HTML)", receiptHistory: "영수증 발행 이력", receiptEmpty: "발행된 영수증 없음.",
    receiptPeriodInvalid: "첫날과 마지막 날을 모두 고르세요.", receiptPeriodError: "기간이 거꾸로이거나 1년보다 김.",
    receiptFailed: "작업 영수증 생성에 실패함."
  },
  en: {
    views: ["Tasks", "Sessions", "Needs you", "Work", "Events", "Messages", "Memos", "Settings", "Docs", "Report", "Tasks"],
    navigation: "Dashboard views", search: "Search this list", filter: "Filter", all: "All",
    taskStates: "Task status", taskTag: "Tag", allTags: "All tags",
    stateLabels: {"": "All", working: "In progress", "waiting-user": "Needs you", quiet: "⚠ No news", idle: "Stopped", review: "Review",
      "waiting-session": "Waiting for session", "to-review": "Review or merge", backlog: "Backlog", "owner-ended": "Session ended", done: "Done", failed: "Failed", declined: "Declined"},
    audience: "Message audience", everyone: "All audiences", user: "People", agent: "Agents",
    delivery: "Delivery status", everyStatus: "All statuses", stone: "Burst the stone", references: "Related links",
    count: (visible, total) => `Showing ${visible} of ${total}`,
    docCount: total => `${total} documents`, itemCount: total => `${total}`, changedCount: n => `${n} changed`,
    expandAll: "Expand all", collapseAll: "Collapse all",
    loading: "Connecting…", live: "Live", clearFilters: "Clear search and filters",
    noMatch: ["Nothing matches", "Try another search or filter."],
    emptyViews: {
      tasks: ["No open tasks", "Give work to the dispatcher, the session that hands work out to the others, or to a session itself, and see here who has it and how far it is."],
      sessions: ["No sessions are running", "Start claude or codex in a terminal and it appears here. If it does not, check the setup with stoner doctor."],
      responses: ["No question is waiting for you", "When a worker asks something or needs permission, it appears here."],
      onlyDispatcher: ["Only the dispatcher is running", "Give it work, or start claude or codex in a terminal, and the session appears here."],
      work: ["No work in a separate worktree in the last 7 days", "When a session works in a worktree, it is grouped here by ticket and branch."],
      events: ["Nothing has happened yet", "Session starts and ends, messages and pull requests are listed here in order."],
      messages: ["No messages yet", "Messages between you and the workers, and among workers, are kept here."],
      memos: ["No memos", "Write down things for later, or what you allow in advance, and they appear here."],
      docs: ["No documents to read", "The stoner guides appear here."]
    },
    close: "Close details",
    auth: "No valid token is saved for this local address. Open the full URL printed in the terminal once.",
    offline: "Cannot reach the local server. If it was restarted, open the new URL.",
    replaced: "stoner was updated, so this page no longer refreshes. Use the window that just opened.",
    replacedDraft: "stoner was updated. You can still send what you were writing here, then use the window that just opened.",
    lost: "Disconnected",
    gone: "Cannot reach stoner on the web. Run stoner top in a terminal to open a new window.",
    goneDraft: "This page can no longer send. Copy what you were writing.",
    reconnect: "To use another browser, choose More → Connect browser in the new window.",
    missing: "Stoner database missing. Waiting for it to appear.",
    schema: "This dashboard and the database schema are incompatible.",
    unavailable: "Refresh failed. Showing the last result.", noData: "Could not load data. Reconnecting.",
    outside: "This item is outside the current list.", edit: "Edit", newMemo: "New memo", compose: "Send message", askKinds: {permission: "Waiting for a permission", choice: "Waiting for a choice", question: "Waiting for a written answer", reply: "Waiting for a reply", action: "Needs your action — to do", run: "Waiting for run approval"},
    reviewScope: "Review repeat approval", grantScope: "Allow identical checks",
    scopeHint: "This turn, directory and command only. Up to 3 uses including this one, for 15 minutes. Revoke at any time.",
    recommend: "Recommended", expiresAt: "Respond by", permissionTitle: "Permission request", commandToRun: "Command to run", cancelTurn: "Deny and stop turn",
    askNotes: {cut: "This command is too long to show in full. Check it and answer in the tab of that session.", connect: "This browser is not connected, so it cannot answer. In the browser that opened first, use More → Connect another browser. If it is gone, run stoner top --web-stop and then stoner top in a terminal.", tab: "Prompt waiting in its tab — open 'Show tab screen' below to see it and answer", tabMany: "This tab may have more than one prompt — open 'Show tab screen' below and check the command before you answer", codex: "Review the Codex screen, then choose an option below.", reply: "Waiting for your reply.",
      replyMissing: "The original question is unavailable. Open the chat to check.",
      action: "No question to answer — do the above, then tell the session with a message", actionMissing: "No question and no recorded action — message the session to ask what it needs",
      run: "Find the post with this number in the run approval conversation and approve or deny it there. The web cannot approve it.",
      runHere: "Open the content to read it. You can deny it here. Approve it in the run approval conversation, in the post with this number. If approval in Top is on, a button to approve appears below the content."},
    runApprove: "Approve run", runApproveSure: "Press again to run", runApproveHint: {
      button: "The file above runs at once. The run approval conversation is told as well.",
      auth: "An authentication window opens on the Mac that runs this stoner. Check that the number and sha256 match, then confirm with Touch ID or the password."},
    runApproveCaution: "The description and the sender are unverified. What runs is the file content below.",
    runShow: "Show content", runDeny: "Deny run", runDenySure: "Press again to deny",
    runCaution: "This is the stored record and the file as it is now, not a basis for approval. To approve, read the post in the approval conversation.",
    runFacts: {summary: "Description by the requester (unverified)", path: "File", sha256: "sha256", who: "Registered by (self-declared)", created: "Registered", expires: "Expires"},
    runContent: lines => `File content · ${lines} lines · same as registered`,
    runMasked: n => `⚠ Masked lines below: ${n}. They may hold commands, so read the original and approve in the run approval conversation.`, runClosed: "This request is already closed.",
    askReissued: (since, tokens) => `Reopened after its button expired — first shown ${since}${tokens ? ` · earlier token ${tokens}` : ""}`,
    askMany: "This tab may have more than one prompt. Check the command in the tab before you answer.",
    askUnknown: "❔ Kind not recognized: read the command before you press", responseClosed: "This question is closed, so you are back at the list", askElsewhere: "This view is read-only (stoner top --read-only)", allow: "Allow", deny: "Deny", denyWhy: "Reason to deny (optional)", typeAllow: "type 'allow'",
    askDangerSeen: kind => `⚠ Risky action (${kind})`,
    askMasked: runs => "A part that looks like a secret is hidden. " + (runs === "runs" ? "A command may run inside it. Check the whole command in the tab of that session, then type 'allow'." : "Check the command, then type 'allow'."),
    askType: "To allow it, type 'allow'. You can deny it at once.", answerMissed: "Not delivered. The worker is still waiting.", answerUnsure: "It is unknown whether this arrived. Check the tab screen.", saidBefore: "What the worker said before it asked", runsIn: "Runs in", messageHidden: "The text of this message is not available here. Only text that is confirmed to come from a session on this computer is.", operatorRequired: "Only a connected browser can do this. In the browser that opened first, use More → Connect another browser.", confirmDanger: "Type 'allow' first", permissionAtTerminal: "Permissions are answered only with channel buttons or at the computer",
    openChat: "Open chat", original: "Background and original request", decisions: n => n === 1 ? "1 decision" : `${n} decisions`, answer: "Send answer", showScreen: "🖥 Show tab screen", focusSession: "⇥ Go to session tab", focusFailed: "Could not focus", refreshScreen: "↻ Read again", protectedSession: "The web does not type into dispatcher or guarded session tabs",
    screenChanged: "The screen changed — check the new screen and press again", noTerminal: "The tab of this worker was not found, so its screen cannot be shown. You can still send it a message. Answer an open prompt in that tab on the computer.", keyFailed: "Key input failed", noOwner: "no owning session", ownerEnded: "owning session ended",
    cancel: "Cancel", save: "Save", send: "Send", nextStep: "Next step", subject: "Subject", body: "Body", recipient: "Recipient session",
    saving: "Saving…", stored: "Saved", sent: "Message queued",
    selectSession: "Search session name, agent or ID", noSessions: "No sessions available.", noSessionMatch: "No matching sessions",
    editTags: "Edit tags", addTag: "Search tags to add", removeTag: name => `Remove #${name}`, noTags: "No tags attached",
    newTag: name => `Create and add #${name}`, newTagDescription: name => `Description for #${name}`,
    tagDefinition: "Check the new tag name and description.",
    editJson: "Edit as JSON", jsonHint: "Only keys editable here. If any entry is wrong, nothing is saved.",
    invalidJson: "Enter a JSON object ({\"key\": \"value\"}). Every value must be a string.",
    readOnlySetting: "Key not editable here (change it in a terminal)", invalidSetting: "Key with an invalid value",
    editTaskState: "Change status", taskState: "Status", waitingDetails: "Waiting session or reason",
    taskDetailTags: "Tags", taskDone: "Mark as done", flow: "Flow (request → assignment → reply)", thisMessage: "This message", lastActivity: "Last activity",
    waitingNoteHint: "For example, waiting for the Dispatcher session’s review", waitingNote: text => `Waiting details: ${text}`,
    noWaitingNote: "Waiting session not recorded",
    availableTags: "Available tags", noTagMatch: "No matching tags",
    recommendedSessions: "Suggested sessions", recentActivity: "By recent activity", searchResults: "Search results",
    invalid: "Check the entered values.", decideInPrompt: "Not sent. Allow or deny in the prompt, not in a message.",
    maybeDecision: "Not sent yet. To allow or deny, use the prompt. To send this as a message, press Send again.",
    promptClosed: "Not sent: the prompt has closed. Send again to send it as a message.", conflict: "This item changed elsewhere. Close and reopen the editor.",
    missingRow: "This item is unavailable.", protected: "This item is protected from web edits.",
    writeDenied: "The server does not have permission to write to the database.",
    writeBusy: "The database is busy. Try again in a moment.",
    saveFailed: "Could not save. Your input is still here.",
    readonly: "This dashboard is read-only. Reopen it in write mode.",
    origin: "Reopen the dashboard at its current server address and try again.",
    moreWorktrees: n => `+${n} more`,
    sessionRole: "Role", dispatcherRole: "Dispatcher", sessionTags: "Tags",
    resultLeft: "Left", resultDone: "Done", noResults: "No key results yet.",
    goals: "Goals", goalLead: "Goal lead", goalWorker: "Worker", otherSessions: "Other sessions",
    keyResults: "Key results", goalDue: "Due", overdue: days => `${days} day${days === 1 ? "" : "s"} overdue`, offlineLead: "Goal lead offline", noLead: "Goal lead unassigned",
    goalActivity: g => `Open tasks ${g.open_tasks} · Working ${g.working_tasks} · Online workers ${g.workers.length}`,
    workedTrees: "Worked in", otherRepo: "Unclassified repository",
    moreWorkedTrees: n => `Show ${n} more worktrees`, lookedTrees: n => `Viewed ${n} worktrees`,
    weeklyTitle: "Weekly report", weeklySummary: "Include summary", weeklyPublish: "Publish report",
    weeklyGenerating: "Generating the weekly report. You can keep working in other tabs.",
    weeklyPublished: "Weekly report published.", weeklyHistory: "Weekly publication history", weeklyEmpty: "No published reports.",
    weeklyDetails: "Details", weeklyOlder: "{n} earlier", weeklyEarlier: "Earlier publication",
    weeklyOpen: "Open report (HTML)", weeklyClose: "Dismiss notification", weeklyThisWeek: "This week", reportNow: "Now", reportPublishGroup: "Publish",
    weeklyLastWeek: "Last week", weeklyPick: "Pick a week", weeklyPickInvalid: "Choose a day in the week you want.",
    weeklyPeriod: "Future weeks and weeks more than a year ago cannot be chosen.",
    reportSummaryFailed: "The summary failed. The report was published without it.",
    reportSummaryUnapproved: "Approve the summary command in the terminal first.",
    reportNoSummaryCommand: "No summary command is configured.", reportSaveFailed: "Could not save the HTML report.",
    reportGenerateFailed: "Could not generate the weekly report.", reportBusy: "A report is already in progress.",
    reportDisabled: "Reports are disabled.",
    receiptTitle: "Work receipt", receiptPeriod: "Period", receiptRecent: "Last 30 days", receiptCustom: "Custom",
    receiptFrom: "First day", receiptTo: "Last day", receiptSummary: "Include summary",
    receiptShort: "Show frequent short prompts (prints prompt text)", receiptPublish: "Issue receipt",
    receiptGenerating: "Generating the work receipt. Reading transcripts can take a while.", receiptPublished: "Work receipt issued.",
    receiptOpen: "Open receipt (HTML)", receiptHistory: "Receipt history", receiptEmpty: "No issued receipts.",
    receiptPeriodInvalid: "Choose both the first and the last day.", receiptPeriodError: "The period is reversed or longer than a year.",
    receiptFailed: "Could not generate the work receipt."
  }
};
// The board is another layout of the task page, not a page of its own in the navigation.
const views = ["tasks", "sessions", "responses", "work", "events", "messages", "memos", "settings", "docs", "report", "board"];
const primaryTaskStates = ["", "waiting-user", "quiet", "working", "idle", "to-review", "backlog", "done"];
const taskStateGroups = {review: "to-review", "waiting-session": "working", "owner-ended": "backlog"};
const editableTaskStates = ["working", "waiting-user", "review", "waiting-session", "done", "failed", "declined"];
const keyColumn = {tasks: 2, sessions: 2, responses: 1, work: 2, events: 1, messages: 1, memos: 1, settings: 0, docs: 0};
const element = id => document.getElementById(id);
const ui = Object.fromEntries(["views", "status", "updated", "heading", "controls", "search", "audience", "filter", "headers", "rows",
  "results", "count", "empty", "empty-news", "report", "stone", "task-states", "detail", "detail-title", "close", "facts", "links", "references",
  "session-tags", "session-worktrees", "thread", "thread-title", "thread-steps", "new-item", "edit-item", "edit-task-state", "task-quick-done", "task-quick-status", "editor",
  "edit-form", "edit-title", "edit-fields", "edit-error", "cancel-edit", "save-edit", "pr-panel", "pr-title", "pr-form", "pr-repos", "pr-load", "pr-status", "pr-results",
  "weekly-controls", "weekly-title", "weekly-summary",
  "weekly-summary-label", "weekly-publish", "weekly-progress", "weekly-spinner", "weekly-status", "weekly-dismiss",
  "weekly-result", "weekly-period-label", "weekly-period", "weekly-this", "weekly-this-label", "weekly-last",
  "weekly-last-label", "weekly-pick", "weekly-pick-label", "weekly-day", "weekly-card-status", "weekly-card-result",
  "report-now-label", "report-publish-label", "weekly-history", "weekly-history-title", "weekly-empty", "weekly-entries", "receipt-controls", "receipt-title", "receipt-period-label", "receipt-recent", "receipt-recent-label",
  "receipt-custom", "receipt-custom-label", "receipt-dates", "receipt-from", "receipt-to", "receipt-summary", "receipt-summary-label",
  "receipt-short", "receipt-short-label", "receipt-publish", "receipt-status", "receipt-result", "receipt-history",
  "receipt-history-title", "receipt-empty", "receipt-entries", "toggle-sections", "server-notice"].map(id => [id, element(id)]));
const interval = Number(document.documentElement.dataset.interval);
const writable = document.documentElement.dataset.writable === "true";
const tokenKey = "stoner-top-token";
const fragment = location.hash.slice(1);

function savedToken(key) {
  for (const storage of ["localStorage", "sessionStorage"]) {
    try {
      const value = window[storage].getItem(key);
      if (value) return value;
    } catch {
      // Some browsers disable one or both stores.
    }
  }
  return null;
}

const [opened, credential, pairCode] = fragment.split(".");
// 다른 브라우저 연결 링크(#token.pair.code): 코드를 이 브라우저 전용 운영자 키로 바꾼 뒤 다시 읽음
const pairing = credential === "pair" && Boolean(pairCode);
const token = opened || savedToken(tokenKey);
const operatorKey = "stoner-top-operator";
const operator = (!pairing && credential) || (savedToken(tokenKey) === token && savedToken(operatorKey));
const personal = Boolean(writable && operator);
function apiHeaders(privateView = false) {
  return {"X-Stoner-Token": token, "X-Stoner-Page": pageState(),
    ...(privateView && personal ? {"X-Stoner-Operator": operator} : {})};
}
// An upgrade retires the server behind this page. It waits for pages that say they hold unsent text.
const pageId = crypto.randomUUID();
let replaced = false, leaving = false, told = "";
const stranded = () => personal ? dispatchInbox.stranded() : [];
const unsavedText = new Map();  // of the editor (keepTyping)
const unsent = () => conversation.unsent() || board.unsent() || Boolean(stranded().length) || dispatcher.unsent() || ui.editor.open || unsavedText.size > 0 ||
  [...document.querySelectorAll("input.setting-input")].some(input => input.value !== input.defaultValue);
// sendable: the server can still save what this page sends.
function serverNotice(sendable) {
  const draft = unsent();
  const keys = sendable ? (replaced ? [draft ? "replacedDraft" : "replaced"] : []) : [...(draft ? ["goneDraft"] : []), replaced ? "replaced" : "gone"];
  if (keys.length && personal) keys.push("reconnect");
  const text = keys.map(key => words()[key]).join(" ");
  const kept = sendable ? [] : stranded();
  if (ui["server-notice"].textContent !== text + kept.join("")) {
    ui["server-notice"].replaceChildren(text, ...kept.map(body => node("pre", body)));
  }
  ui["server-notice"].hidden = !text;
}
function pageState() {
  told = unsent() ? "draft" : "";
  return pageId + (told && ";" + told);
}
function tellServer(state = pageState()) {
  return fetch("/api/dashboard-instance", {headers: {"X-Stoner-Token": token, "X-Stoner-Page": state}, keepalive: true}).catch(() => null);
}
// Answers and messages that were being written stay in this tab, also when a phone drops the page or it is reloaded. They are gone when
// the tab closes. The dispatcher keeps its own draft.
const draftKey = "stoner-top-unsent";
function keepDrafts() {
  if (!personal) return;
  try {
    const kept = {board: board.store(), talk: conversation.keep(), lost: board.lost(), moves: boardMoves.store(), typed: [...unsavedText]};
    if (Object.values(kept).some(list => list.length)) sessionStorage.setItem(draftKey, JSON.stringify(kept));
    else sessionStorage.removeItem(draftKey);
  } catch { /* no storage: leaving still asks */ }
}
function takeDrafts() {  // the page has them now: a copy of this tab must not send them once more
  try {
    const kept = JSON.parse(sessionStorage.getItem(draftKey) || "{}");
    sessionStorage.removeItem(draftKey);
    return kept;
  } catch {
    return {};
  }
}
document.addEventListener("visibilitychange", () => { if (document.hidden) keepDrafts(); else takeDrafts(); });
let agreed = [];  // the texts that the question before leaving is about, until its answer is known
addEventListener("pagehide", () => {
  agreed.forEach(text => { text.agreed = true; });
  keepDrafts();
});
if (personal) try {
  const kept = takeDrafts();
  board.restore(kept.board || []);
  conversation.restore(kept.talk || []);
  board.relog(kept.lost || []);
  boardMoves.restore(kept.moves || []);
  (kept.typed || []).forEach(([key, text]) => unsavedText.set(key, text));
} catch { /* written by another version */ }
addEventListener("beforeunload", event => {
  const texts = [...unsavedText.values()];
  agreed = [];
  if (!conversation.unsent() && !board.unsent() && !openText() && texts.every(text => text.agreed)) return;
  event.preventDefault();
  // Text that waits in a closed editor asks until the user leaves in spite of it (pagehide), and then no more. To stay is no such answer.
  // A page that nobody touched yet shows no question.
  if (navigator.userActivation?.hasBeenActive !== false) agreed = texts;
  // Nothing tells that the user stays, but then the page lives on. A page that goes is gone before this. When it is slow, it asks once more.
  // The page stands still while the question is open. The first timer runs when it is answered, and the second starts only then.
  setTimeout(() => setTimeout(() => { agreed = []; }, 1000));
});
for (const kind of ["pointerdown", "keydown"]) addEventListener(kind, () => { agreed = []; }, true);
// Chromium hides a closing page after pagehide. Its last word must stay "closed".
addEventListener("pagehide", () => { leaving = true; if (told || unsent()) tellServer(pageId + ";closed"); });
addEventListener("pageshow", () => { leaving = false; });
// Do not wait for the next refresh to say that there is unsent text: the interval can be long.
document.addEventListener("input", async () => {
  if ((unsent() ? "draft" : "") !== told && !await tellServer()) poll();
  if (replaced && !timer && !inFlight) poll();
});
if (personal) {
  document.documentElement.dataset.personal = "true";
  ui.stone.closest(".brand").after(ui.views);
}
let tokenSaved = false;

function rememberToken() {
  if (tokenSaved || pairing) return;
  for (const storage of ["localStorage", "sessionStorage"]) {
    try {
      if (personal) window[storage].setItem(operatorKey, operator);
      else window[storage].removeItem(operatorKey);
      window[storage].setItem(tokenKey, token);
      tokenSaved = true;
      if (fragment) history.replaceState(history.state, "", location.pathname + location.search);
      return;
    } catch {
      // If both stores are unavailable, leave the URL intact for reload.
    }
  }
}
const states = Object.fromEntries(views.map(view => [view, {search: "", filter: "", audience: "", status: "", selected: null, data: null}]));
if (personal) states.dispatcher = {data:null};
let active = views[0];
let responseCount = 0;  // questions
let ownActions = 0;  // to do by hand: "Needs you" of the tasks counts them too, so the badge does
let language = document.documentElement.lang;
let timer;
let inFlight;
let authFailed = !token;
const words = () => labels[language];
const settingFeedback = new Map();
let quickTaskDone, focusConversation;
const compact = matchMedia("(max-width: 1000px)");
const touchPointer = matchMedia("(pointer: coarse)");
const taskList = () => personal && active === "tasks";
// These lists stay whole. What is picked opens in the pane at the right (side-pane.js).
const paneList = () => personal && ["tasks", "messages", "memos"].includes(active);
const inlineDetail = () => !paneList() && compact.matches && !document.body.classList.contains("worker-open");

// Hidden table columns no longer take up space. A wider colspan would create
// empty columns and squeeze the title when a session is opened or resized.
function fitGoalHeadings() {
  if (active !== "sessions" || !states.sessions.data?.goals?.length) return;
  const headings = ui.rows.querySelectorAll(".goal-heading > td");
  if (!headings.length) return;
  // A search can match an unassigned goal with no live session rows.
  if (!ui.rows.querySelector("tr[data-id]")) {
    ui.empty.hidden = ui.count.hidden = true;
    emptyNews("");
  }
  const shown = [...ui.headers.querySelectorAll("th")].filter(th => getComputedStyle(th).display !== "none").length;
  for (const td of headings) if (shown && td.colSpan !== shown) td.colSpan = shown;
}
matchMedia("(max-width: 1200px)").addEventListener("change", fitGoalHeadings);

function placeDetail() {
  const selected = inlineDetail() && !ui.detail.hidden
    ? [...ui.rows.children].find(row => row.dataset.id === states[active].selected)
    : null;
  fitGoalHeadings();
  const current = ui.detail.closest(".inline-detail");
  // Group headings and the chat must span the same visible columns. A wider
  // heading creates empty columns on tablets, squeezing the title and editor.
  const fit = () => {
    // Measure after insertion. An undocked detail temporarily hides columns.
    const spans = ui.rows.querySelectorAll(".inline-detail > td, .task-section > td");
    if (!spans.length) return;
    const columns = !selected ? ui.headers.querySelectorAll("th") : selected.cells;
    const span = [...columns].filter(cell => getComputedStyle(cell).display !== "none").length;
    for (const cell of spans) if (cell.colSpan !== span) cell.colSpan = span;
  };
  if (current && selected && current === selected.nextElementSibling) {
    fit();
    return;
  }
  const focused = ui.detail.contains(document.activeElement) ? document.activeElement : null;
  if (current) {
    ui.results.append(ui.detail);
    current.remove();
  }
  if (selected) {
    const row = node("tr");
    row.className = "inline-detail";
    const cell = node("td");
    cell.append(ui.detail);
    row.append(cell);
    selected.after(row);
  }
  fit();
  focused?.focus({preventScroll: true});
}

compact.addEventListener("change", placeDetail);

function node(tag, value) {
  const el = document.createElement(tag);
  if (value != null) el.textContent = value;
  return el;
}

function status(key, error = false) {
  const text = words()[key];
  if (ui.status.textContent !== text) ui.status.textContent = text;
  ui.status.dataset.error = error;
}

function chosen(state) {
  return state.data?.rows?.find(row => row.id === state.selected) || (state.linked?.id === state.selected ? state.linked : undefined);
}

function rowTitle(row) {
  return row.dispatcher && language === "ko" ? "디스패처" : row.cells[keyColumn[active]] || row.id;
}

function goalLabel(row) {
  if (!row.session?.goals?.length) return "";
  return row.session.role.startsWith("goal:") ? words().goalLead : words().goalWorker;
}

function goalNames(row) {
  return (row.session?.goals || []).map(name => "#" + name).join(" ");
}

function shortSessionId(sid) {
  return sid?.slice(0, 8);
}

// The board decides what a task counts as (top_board.agree). A row that came by a link has no place yet.
function taskState(row) {
  if (row.place) return row.place;
  if (row.state === "waiting-session" && row.ask) return "waiting-user";  // 기다리는 동안 물은 것이 있음
  return taskStateGroups[row.state] || row.state;
}

// What the user has just answered is on its way back to work. "Stopped" next to it read as if the answer had failed.
const stateText = row => {
  const state = taskState(row);
  return (state === "idle" || row.place && row.state === "idle") && row.answered === "ok" ? inLanguage("답함", "Answered") : words().stateLabels[state] || "";
};

function taskMatches(row, key) {
  return !key || (key === "quiet" ? row.quiet : taskState(row) === key);
}

function isDispatcher(row) {
  return personal && active === "sessions" && row.session?.role === "dispatcher";
}

// A historical link can resolve to a task outside the server's recent rows.
// Include it in the same list, counts and filters as the other tasks.
function listRows(state) {
  const rows = state.data?.rows || [];
  if (taskList() && state.linked && !rows.some(row => row.id === state.linked.id)) return [...rows, state.linked];
  return rows;
}

// Keep draft text in the editors. A collapsed row only gets a status and one
// task-bound, operator-visible excerpt, never the last turn of a shared session.
function refreshTaskSummaries() {
  if (!taskList()) return;
  const state = states.tasks;
  const rows = new Map(listRows(state).map(row => [row.id, row]));
  for (const tr of ui.rows.children) {
    const row = rows.get(tr.dataset.id);
    const line = tr.querySelector(".task-summary");
    if (!row || !line) continue;
    const desk = dispatcher.taskActivity(row.id);
    const worker = state.data?.previews?.[row.id];
    const latest = !worker || desk.last?.time > worker.time ? desk.last : worker;
    const workerDraft = conversation.hasDraft(row);
    const workerUnread = dispatchInbox.workerUnread.has(worker?.id);
    const key = JSON.stringify([language, latest?.id, workerDraft, desk.draft, desk.unread, workerUnread]);
    if (line.dataset.key === key) continue;
    const focused = line.contains(document.activeElement) && document.activeElement;
    line.dataset.key = key;
    line.replaceChildren();
    const canAsk = Boolean(row.binding?.task && row.message?.to && !row.managed);
    const openReply = id => {
      if (canAsk && id === desk.last?.id) chooseRow(row.id, true);
      else dispatchHistory.open({id});
    };
    if (workerDraft || desk.draft) {
      const viaDesk = canAsk && desk.draft && !workerDraft;
      const draft = node("button", language === "ko" ? "작성 중" : "Draft");
      draft.className = "task-draft";
      draft.type = "button";
      draft.title = viaDesk ? (language === "ko" ? "디스패처 질문 이어 쓰기" : "Resume dispatcher draft") :
        (language === "ko" ? "답장 이어 쓰기" : "Resume reply");
      draft.onclick = () => {
        chooseRow(row.id, viaDesk);
        if (!viaDesk) conversation.focus();
      };
      line.append(draft);
    }
    if (desk.unread || workerUnread) {
      const badge = node("button", language === "ko" ? "새 답변" : "New reply");
      badge.className = "task-unread";
      badge.type = "button";
      badge.onclick = () => {
        if (workerUnread && (!desk.unread || latest === worker)) tr.querySelector(".row-title").click();
        else openReply(desk.unread);
      };
      line.append(badge);
    }
    if (latest?.text && !row.reason && row.state !== "waiting-session") {
      const person = latest === worker ? row.cells[3] : words().dispatcherRole;
      const by = latest.mine ? (language === "ko" ? "나" : "You") + " → " + person : person;
      const openDesk = latest === desk.last;
      const snippet = node(openDesk ? "button" : "span", latest.decision ? (language === "ko" ? "나 → " + person + " · " + (latest.decision === "allow" ? "✓ 허용함" : "✕ 거부함") :
        "You → " + person + " · " + (latest.decision === "allow" ? "✓ Allowed" : "✕ Denied")) :
        by + " · " + latest.text.replace(/\s+/g, " ").slice(0, 121));
      snippet.className = "task-snippet";
      if (openDesk) {
        snippet.type = "button";
        snippet.title = language === "ko" ? "이 일의 디스패처 대화 열기" : "Open this task’s dispatcher chat";
        snippet.onclick = () => openReply(latest.id);
      }
      line.append(snippet);
    }
    if (focused) focusRow(row.id, focused);
  }
}

function visibleRows(state) {
  const query = state.search.trim().toLocaleLowerCase(language);
  return listRows(state).filter(row => !isDispatcher(row) &&
    (active !== "tasks" || taskMatches(row, state.status)) &&
    (!state.audience || row.audience === state.audience) &&
    (!state.filter || row.filters.includes(state.filter)) &&
    (!query || [...row.cells, ...row.filters, ...row.facts.map(([, value]) => value), row.goalLead ? "#" + row.goalLead : "",
      ...(row.session ? [row.session.role, goalNames(row), goalLabel(row), ...row.session.tags.map(([name]) => "#" + name),
        ...row.session.worktrees.worked.flat(), ...row.session.worktrees.looked.flat()] : []),
      row.reason || "", row.preview || "", row.id, row.ask?.summary || "", row.message?.to || "", rowTitle(row),
      active === "tasks" ? words().stateLabels[taskState(row)] || "" : ""].some(
      text => text.toLocaleLowerCase(language).includes(query)
    ))
  );
}

function selectRow(id) {
  Object.assign(states[active], {selected:id, info:false, source:"all"});
  dispatcher.leave();
  if (active === "docs") ui.detail.scrollTop = 0;  // 문서를 바꾸면 본문 맨 위부터
  for (const row of ui.rows.children) {
    if (!row.dataset.id) continue;
    row.dataset.selected = row.dataset.id === id;
    row.querySelector(".row-title")?.setAttribute("aria-expanded", row.dataset.selected);
  }
  renderDetail();
}

function chooseRow(id, openDesk = false) {
  selectRow(id);
  // A question for the dispatcher that was left half written: open it, unless the agent waits for an answer.
  const row = taskList() && chosen(states.tasks);
  if (row && !row.ask && row.binding?.task && !row.managed && dispatcher.taskActivity(row.id).draft && !conversation.hasDraft(row)) openDesk = true;
  if (openDesk) dispatcher.ask();
  else topNav.save();
}

function pressRow(id) {
  chooseRow(id);
  ui.detail.scrollTop = 0;
  // A tap opens the transcript without raising the on-screen keyboard.
  if (!touchPointer.matches && conversation.focus()) return;
  if (!paneList() || listPane.covers()) ui.close.focus({preventScroll:paneList()});  // beside the list, the keys go on in the list
}

async function postWrite(path, payload, requestId) {
  const response = await fetch(path, {
    method: "POST",
    headers: {...apiHeaders(true), "X-Stoner-Request": requestId, "Content-Type": "application/json"},
    body: JSON.stringify(payload)
  });
  return {ok: response.ok, status: response.status, result: await response.json()};
}

function settingControl(row) {
  const {edit} = row;
  const isText = !edit.options.length;
  const control = node(isText ? "form" : "div");
  control.className = "setting-control";
  const input = isText ? node("input") : editSelect(edit.options);
  input.className = isText ? "setting-input" : "setting-select";
  input.dataset.version = edit.version;
  input.dataset.lang = language;
  input.dataset.note = edit.note ?? "";
  input.setAttribute("aria-label", edit.description ? row.cells[0] + " · " + edit.description : row.cells[0]);
  input.value = edit.value ?? edit.version;
  if (!isText && input.selectedIndex < 0) {
    input.value = edit.options.find(([, label]) => label === row.cells[1])?.[0] || "";
  }
  const savedValue = input.value;
  if (isText) input.defaultValue = savedValue;
  const notice = node("span");
  notice.className = "setting-feedback";
  notice.setAttribute("role", "status");
  const save = isText ? node("button", words().save) : null;
  if (save) {
    input.type = "text";
    input.maxLength = edit.limit;
    input.autocomplete = "off";
    save.type = "submit";
  }
  function showFeedback() {
    const progress = settingFeedback.get(row.id);
    input.disabled = progress?.code === "saving";
    if (save) save.disabled = input.disabled;
    if (input.disabled) input.value = progress.value;
    notice.textContent = progress ? words()[progress.code] || words().saveFailed : "";
    notice.dataset.error = String(Boolean(progress?.error));
  }
  async function submit(event) {
    event.preventDefault();
    if (input.disabled || input.value === savedValue) return;
    const value = input.value;
    settingFeedback.set(row.id, {code: "saving", value});
    showFeedback();
    try {
      const {ok, result} = await postWrite("/api/settings", {
        key: edit.key, version: edit.version, value
      }, crypto.randomUUID());
      if (ok) {
        const current = states.settings.data?.rows.find(item => item.id === row.id);
        if (current?.edit.version === edit.version) {
          current.edit.version = result.version ?? value;
          if (result.version) current.edit.value = value;
        }
        if (active === "settings") stopPolling();
      }
      settingFeedback.set(row.id, ok ? {code: "stored"} : {code: result.error, error: true});
    } catch {
      settingFeedback.set(row.id, {code: "offline", error: true});
    }
    if (active === "settings") {
      renderRows(states.settings, false);
      poll();
    }
  }
  if (save) control.addEventListener("submit", submit);
  else input.addEventListener("change", submit);
  showFeedback();
  control.append(input);
  if (save) control.append(save);
  control.append(notice);
  if (edit.note) control.append(node("small", edit.note));
  return control;
}

// Keep closed sessions available for review without displacing active work.
const taskSections = new Set();
function groupTaskRows(state, rows, built) {
  const groups = {"owner-ended": [], done: []};
  const items = [], pinned = [];
  for (const [i, row] of rows.entries()) {
    const group = groups[row.state];
    if (dispatchInbox.pinned.has("task:" + row.id)) pinned.push(built[i]);
    else if (group && !row.ask) group.push(built[i]);
    else items.push(built[i]);
  }
  for (const [key, entries] of Object.entries(groups)) {
    if (!entries.length) continue;
    if (entries.some(tr => tr.dataset.id === state.selected)) taskSections.add(key);
    const expanded = taskSections.has(key);
    const title = key === "done" ? words().stateLabels.done :
      language === "ko" ? "세션 종료 · 확인 필요" : "Ended sessions · review";
    const section = node("tr");
    section.className = "task-section";
    const cell = node("td");
    const toggle = node("button", (expanded ? "▾ " : "▸ ") + title + "  " + entries.length);
    toggle.dataset.section = key;
    toggle.setAttribute("aria-expanded", String(expanded));
    toggle.onclick = () => {
      if (expanded) {
        taskSections.delete(key);
        if (entries.some(tr => tr.dataset.id === state.selected)) chooseRow(null);
      } else taskSections.add(key);
      renderRows(state);
      topNav.save();
      ui.rows.querySelector('[data-section="' + key + '"]')?.focus({preventScroll:true});
    };
    cell.append(toggle);
    section.append(cell);
    items.push(section);
    if (expanded) items.push(...entries);
  }
  return [...pinned, ...items];
}

// Whole calendar days since a YYYY-MM-DD date, in the viewer's time zone.
function daysPast(date) {
  const now = new Date();
  return Math.round((Date.UTC(now.getFullYear(), now.getMonth(), now.getDate()) - Date.parse(date + "T00:00:00Z")) / 86400000);
}

// Goals that the user opened or closed. An overdue goal starts open, because what is left matters most there.
const goalOpen = new Map();
// Only the operator's browser has these. Other pages show the heading without a button.
const goalResults = name => {
  const plans = states.dispatcher?.data?.goals;
  return plans && Object.hasOwn(plans, name) ? plans[name] : null;
};
const goalIsOpen = goal => goalOpen.get(goal.name) ?? daysPast(goal.due) > 0;

function goalPlan(goal) {
  const {aim, results} = goalResults(goal.name);
  const box = node("div");
  box.className = "goal-plan";
  box.id = "goal-plan-" + goal.name;
  const list = node("ul");
  for (const {text, done, evidence} of results) {
    const item = node("li");
    item.dataset.done = String(done);
    const state = node("b", done ? words().resultDone : words().resultLeft);
    item.append(state, node("span", text));
    if (evidence) item.append(node("small", evidence));
    list.append(item);
  }
  box.append(node("p", aim), results.length ? list : node("p", words().noResults));
  return box;
}

// Group headings never become message targets. One session
// can have several matching tasks, but it keeps a single row and draft.
function groupSessions(state, rows, built) {
  const entries = new Map(rows.map((row, i) => [row.id, built[i]]));
  const items = [];
  const term = state.search.trim().toLocaleLowerCase(language);
  const matches = goal => ("#" + goal.name).toLocaleLowerCase(language).includes(term);
  const groups = state.data.goals;
  function heading(title) {
    const tr = node("tr"), td = node("td"), line = node("div");
    tr.className = "goal-heading";
    td.colSpan = state.data.columns.length;
    line.setAttribute("role", "heading");
    line.setAttribute("aria-level", "2");
    line.append(node("strong", title));
    td.append(line);
    tr.append(td);
    items.push(tr);
    return {tr, line};
  }
  // If a shared worker matched a second goal by name, show it there.
  const focused = document.activeElement?.closest(".goal-toggle")?.closest("tr").dataset.goal;
  if (focused) queueMicrotask(() => ui.rows.querySelector(`tr[data-goal="${CSS.escape(focused)}"] .goal-toggle`)?.focus({preventScroll:true}));
  const ordered = term ? [...groups].sort((a,b) => Number(matches(b)) - Number(matches(a))) : groups;
  for (const goal of ordered) {
    const members = [goal.owner, ...goal.workers].filter(id => entries.has(id));
    if (!members.length && (state.filter || !matches(goal))) continue;
    const {tr, line: title} = heading("#" + goal.name);
    tr.dataset.goal = goal.name;
    const planned = Boolean(goalResults(goal.name));
    const line = planned ? node("button") : title;
    if (planned) {
      line.type = "button";
      line.className = "goal-toggle";
      const open = goalIsOpen(goal);
      line.setAttribute("aria-expanded", String(open));
      if (open) line.setAttribute("aria-controls", "goal-plan-" + goal.name);
      line.onclick = () => {
        goalOpen.set(goal.name, !open);
        renderRows(state);
      };
      const chevron = node("span");
      chevron.className = "chevron";
      chevron.setAttribute("aria-hidden", "true");
      line.append(chevron, ...title.childNodes);
      title.append(line);
      if (open) title.after(goalPlan(goal));
    }
    if (goal.status !== "live") {
      const missing = node("b", goal.status === "offline" ? words().offlineLead : words().noLead);
      missing.className = "goal-vacancy";
      line.append(missing);
    }
    const results = node("span", words().keyResults + " " + goal.done + "/" + goal.total);
    const meter = node("progress");
    meter.max = Math.max(1, goal.total);
    meter.value = goal.done;
    meter.setAttribute("aria-hidden", "true");
    results.append(meter);
    const date = node("time", words().goalDue + " " + goal.due);
    date.dateTime = goal.due;
    const late = daysPast(goal.due);
    if (late > 0) {
      date.className = "goal-overdue";
      date.textContent += " · " + words().overdue(late);
    }
    line.append(node("span", words().goalActivity(goal)), results, date);
    for (const sid of members) {
      items.push(entries.get(sid));
      entries.delete(sid);
    }
  }
  if (entries.size && items.length) heading(words().otherSessions);
  return [...items, ...entries.values()];
}

function renderRows(state, preserveSelect = true) {
  const control = document.activeElement;
  const focused = control.closest("tr")?.dataset.id;
  const rows = visibleRows(state);
  // A background status change must not detach a draft under the active filter.
  const selected = taskList() && chosen(state);
  if (selected && !rows.includes(selected)) rows.unshift(selected);
  const editor = control.closest(".setting-control")?.querySelector(".setting-select, .setting-input");
  const focusedEdit = rows.find(row => row.id === focused)?.edit;
  if (preserveSelect && active === "settings" && editor?.dataset.lang === language
      && focusedEdit?.version === editor.dataset.version && (focusedEdit.note ?? "") === editor.dataset.note
      && settingFeedback.get(focused)?.code !== "saving") {
    return;
  }
  const detailFocused = ui.detail.contains(control);
  // Replace only the surrounding rows. Detaching the editor would interrupt IME composition.
  const inline = ui.detail.closest(".inline-detail");
  const keepInline = inline && inlineDetail() && rows.some(row => row.id === state.selected) ? inline : null;
  if (inline && !keepInline) ui.results.append(ui.detail);
  const built = rows.map(row => {
    const tr = node("tr");
    tr.dataset.id = row.id;
    tr.dataset.selected = row.id === state.selected;
    if (personal && active === "tasks" && dispatchInbox.pinned.has("task:" + row.id)) tr.classList.add("pinned-task");
    row.cells.forEach((text, index) => {
      const settingName = active === "settings" && index === 0;
      const td = node(settingName ? "th" : "td");
      if (settingName) {
        td.scope = "row";
        td.className = "setting-name";
      }
      if (index === 0) td.dataset.tone = row.tone;
      if (active === "tasks" && index === 0) {
        const status = taskState(row);
        td.textContent = stateText(row) || text;
        // What the recorded state adds. "Stopped" or "in progress" beside another word would only contradict it.
        if (taskStateGroups[row.state] && status !== row.state && row.state !== "review" || row.ask?.kind === "action") {
          const note = node("small", text);
          note.className = "task-status-note";
          td.append(note);
        }
      } else if (active === "settings" && index === 2 && row.lock) {  // 설명 + 🔒 이유는 작은 보조 글
        const lock = node("small", row.lock);
        lock.className = "setting-lock";
        td.append(node("span", text.split(" · 🔒 ")[0]), lock);
      } else if (active === "settings" && index === 1 && writable && row.edit) {
        td.append(settingControl(row));
      } else if (active !== "settings" && index === keyColumn[active]) {
        const button = node("button", rowTitle(row));
        button.type = "button";
        button.className = "row-title";
        button.setAttribute("aria-expanded", String(row.id === state.selected));
        button.setAttribute("aria-controls", "detail");
        button.addEventListener("click", () => {
          if (state.selected === row.id) {
            closeDetail();
            return;
          }
          pressRow(row.id);
        });
        td.append(button);
        if (taskList()) {
          const summary = node("div");
          summary.className = "task-summary";
          td.append(summary);
        }
        if (active === "responses" && (row.message?.to || row.sessionIdShort)) {
          const short = shortSessionId(row.message?.to) || row.sessionIdShort;
          const sessionId = node("small", (row.taskNumber ? `#${row.taskNumber} · ` : "") + short);
          // Narrow layouts have no session column.
          if (row.taskNumber && row.cells[2]) sessionId.append(node("span", " · " + row.cells[2]));
          sessionId.className = "response-session-id";
          sessionId.title = row.message?.to || "";
          td.append(sessionId);
        }
        if (active === "sessions" && goalLabel(row)) {
          const lead = row.session.role.startsWith("goal:");
          const marker = node("span", (lead ? "" : "↳ ") + goalLabel(row));
          marker.className = "goal-role" + (lead ? " goal-lead" : "");
          if (row.session.goals.length > 1) marker.append(" " + goalNames(row));
          button.setAttribute("aria-label", [goalLabel(row), goalNames(row), rowTitle(row)].join(" · "));
          const identity = node("div");
          identity.className = "session-identity";
          identity.append(marker, button);
          td.prepend(identity);
        }
        if (personal && active === "sessions" && row.cells[3]) {
          const summary = node("span", row.cells[3]);
          summary.className = "session-subtitle";
          td.append(summary);
        }
        if (active === "tasks" && row.state === "waiting-session" && !row.ask) {
          const note = node("div", row.waitingNote ? words().waitingNote(row.waitingNote) : words().noWaitingNote);
          note.className = "task-waiting-note";
          td.append(note);
        } else if (row.reason && (active === "tasks" || (active === "responses" && row.reason !== text))) {
          const note = node("div", row.decisions ? words().decisions(row.decisions.length) + " · " + row.reason : row.reason);
          note.className = "task-reason";
          note.dataset.urgent = String(Boolean(row.quiet) || row.state === "waiting-user" || row.answered === "late");
          if (["ok", "read"].includes(row.answered)) note.dataset.answered = "";
          td.append(note);
        }
        if (active === "messages" && row.reply) button.textContent = "↳ " + button.textContent;
        if (active === "messages" && row.preview) {
          const preview = node("div", row.preview);
          preview.className = "message-preview";
          td.append(preview);
        }
        if (personal && active === "messages" && row.dispatchQuestion) {
          const viewQA = node("button", language === "ko" ? "문답 보기" : "View Q&A");
          viewQA.className = "message-qa";
          viewQA.type = "button";
          viewQA.onclick = () => dispatchHistory.open({id:row.dispatchAnswer || row.dispatchQuestion});
          td.append(viewQA);
        }
        if (active === "sessions" && row.worktree) {
          const meta = node("div");
          meta.className = "row-worktree";
          meta.append(node("span", row.worktree.name));
          if (row.worktree.more) meta.append(node("small", words().moreWorktrees(row.worktree.more)));
          td.append(meta);
        }
      } else if ((active === "tasks" && index >= 3) || (active === "sessions" && index >= 3 && index <= 5)) {
        const cell = node("span", text);
        cell.className = "task-cell-line";
        cell.title = active === "tasks" && index === 4 ? row.facts.find(([label]) => label === words().lastActivity)?.[1] || text : text;
        td.append(cell);
        if (active === "tasks" && index === 3 && row.goalLead) {
          const badge = node("span", "◆ #" + row.goalLead);
          badge.className = "goal-lead task-cell-line";
          badge.title = words().goalLead + " #" + row.goalLead;
          badge.setAttribute("aria-label", badge.title);
          td.append(badge);
        }
      } else {
        td.textContent = text;
      }
      tr.append(td);
    });
    if (taskList() || row.message || row.ask) {
      tr.classList.add("conversation-row");
      tr.addEventListener("click", event => {
        if (event.target.closest("button, input, a, select, textarea") || !getSelection().isCollapsed) return;
        if (!taskList() && state.selected === row.id) conversation.focus();
        else tr.querySelector(".row-title")?.click();
      });
    }
    return tr;
  });
  const grouped = personal && active === "tasks" && !state.filter && !state.status && !state.search.trim();
  const items = active === "sessions" && state.data?.goals?.length ? groupSessions(state, rows, built) :
    grouped ? groupTaskRows(state, rows, built) :
    ["settings", "docs"].includes(active) ? settingSections(state, rows, built) : built;
  const at = keepInline ? items.findIndex(tr => tr.dataset.id === state.selected) : -1;
  if (at >= 0) {
    [...ui.rows.children].forEach(child => { if (child !== keepInline) child.remove(); });
    keepInline.before(...items.slice(0, at + 1));
    keepInline.after(...items.slice(at + 1));
  } else {
    if (keepInline) ui.results.append(ui.detail);
    ui.rows.replaceChildren(...items);
  }
  renderSectionToggle();
  refreshTaskSummaries();
  renderEmpty(state, rows);
  const total = listRows(state).filter(row => !isDispatcher(row)).length;
  ui.count.hidden = !state.data || rows.length === total;
  if (!ui.count.hidden) ui.count.textContent = words().count(rows.length, total);
  placeDetail();
  if (detailFocused) control.focus({preventScroll: true});
  else if (focused) focusRow(focused, control);
}

// 설정: 핵심 설정(section 없음)은 위에 늘 보이고, 나머지는 주제 머리줄을 눌러 펼침. 검색 중이면 모두 펼침
// 열린 섹션은 기억함 (다시 열어도 그대로). 저장소를 못 쓰면 이 탭에서만
const sectionsKey = "stoner-top-open-sections";
const openSections = new Set((() => {
  try {
    return JSON.parse(localStorage.getItem(sectionsKey) || "[]");
  } catch {
    return [];
  }
})());
let openedSection = null;  // 방금 연 섹션: 그 행들만 나타나는 효과

function saveSections() {
  try {
    localStorage.setItem(sectionsKey, JSON.stringify([...openSections]));
  } catch {
    // Storage may be disabled.
  }
}

function toggleSection(state, section, open) {
  if (open) openSections.add(section);
  else openSections.delete(section);
  openedSection = open ? section : null;
  saveSections();
  renderRows(state, false);
  topNav.save();
  ui.rows.querySelector(`.section-head[data-section="${CSS.escape(section)}"]`)?.focus({preventScroll: true});
}

function settingSections(state, rows, built) {
  const searching = Boolean(state.search.trim());
  const out = [];
  let current = null;
  rows.forEach((row, index) => {
    const section = row.section || "";
    const open = searching || openSections.has(section);
    if (section && section !== current) {
      current = section;
      const members = rows.filter(item => item.section === section);
      const tr = node("tr");
      tr.className = "setting-section";
      const th = node("th");
      th.colSpan = row.cells.length;
      th.scope = "rowgroup";
      // 머리줄 전체가 버튼: 돌아가는 화살표 + 제목 + 개수 배지 (설정은 바뀐 값 수도)
      const button = node("button");
      button.type = "button";
      button.className = "section-head";
      button.dataset.section = section;
      button.setAttribute("aria-expanded", String(open));
      const chevron = node("span");
      chevron.className = "chevron";
      chevron.setAttribute("aria-hidden", "true");
      const badges = node("span");
      badges.className = "section-badges";
      badges.append(node("span", active === "docs" ? words().docCount(members.length) : words().itemCount(members.length)));
      const changed = members.filter(item => item.changed).length;
      if (active === "settings" && changed) {
        const badge = node("span", words().changedCount(changed));
        badge.className = "changed";
        badges.append(badge);
      }
      button.append(chevron, node("span", section), badges);
      button.addEventListener("click", () => toggleSection(state, section, !open));
      button.addEventListener("keydown", event => {  // ↑↓ 로 섹션 머리줄 사이 이동
        if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
        const heads = [...ui.rows.querySelectorAll(".section-head")];
        const next = heads[heads.indexOf(button) + (event.key === "ArrowDown" ? 1 : -1)];
        if (next) {
          event.preventDefault();
          next.focus();
        }
      });
      th.append(button);
      tr.append(th);
      out.push(tr);
    }
    if (!section || open) {
      if (section) built[index].classList.add("in-section");  // 머리줄 아래로 들여쓴 하위 행
      if (section && section === openedSection) built[index].classList.add("section-appear");
      out.push(built[index]);
    }
  });
  openedSection = null;
  return out;
}

ui["toggle-sections"].addEventListener("click", () => {
  const state = states[active];
  const sections = [...new Set((state.data?.rows || []).map(row => row.section).filter(Boolean))];
  const openAll = !sections.every(section => openSections.has(section));
  sections.forEach(section => openAll ? openSections.add(section) : openSections.delete(section));
  saveSections();
  renderRows(state, false);
  topNav.save();
  renderSectionToggle();
});

function renderSectionToggle() {
  const toggle = ui["toggle-sections"];
  const state = states[active];
  const sections = [...new Set((state.data?.rows || []).map(row => row.section).filter(Boolean))];
  toggle.hidden = !["settings", "docs"].includes(active) || !sections.length;
  toggle.textContent = sections.every(section => openSections.has(section)) ? words().collapseAll : words().expandAll;
}

// 문서: 서버가 바꾼 HTML (글은 모두 escape, 링크는 문서 안·머리글·http(s) 만). 문서 안 링크는 그 문서로, 머리글 링크는 그 자리로
const docViews = new Map();

// mermaid: 함께 들어 있는 /vendor/mermaid.min.js 를 mermaid 블록이 있는 문서를 처음 열 때만 불러옴 (CDN 안 씀).
// securityLevel strict, 그리지 못한 블록은 코드 그대로
let mermaidReady;

function loadMermaid() {
  mermaidReady ??= new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "/vendor/mermaid.min.js";
    script.onload = () => {
      const dark = matchMedia("(prefers-color-scheme: dark)").matches;
      // HTML 글상자(foreignObject)는 잰 크기와 그린 글꼴이 달라 글자가 잘림 → SVG 글자로 그리고 대시보드 글꼴로 맞춤
      const fontFamily = getComputedStyle(document.body).fontFamily;
      window.mermaid.initialize({startOnLoad: false, securityLevel: "strict", theme: dark ? "dark" : "neutral",
        fontFamily, themeVariables: {fontFamily}, htmlLabels: false, flowchart: {htmlLabels: false}});
      resolve(window.mermaid);
    };
    script.onerror = reject;
    document.head.append(script);
  });
  return mermaidReady;
}

async function renderMermaid(view) {
  let mermaid;
  try {
    mermaid = await loadMermaid();
  } catch {
    return;
  }
  let index = 0;
  for (const block of view.querySelectorAll("pre[data-mermaid]")) {
    try {
      // SVG 글자는 <b>·<i> 같은 꾸밈 태그를 글자 그대로 보여 줌 → 그리기 전에 뺌 (<br> 줄바꿈은 mermaid 가 처리)
      const source = block.textContent.replace(/<\/?(b|i|u|em|strong|small|code)\s*>/gi, "");
      const {svg} = await mermaid.render(`mermaid-${Date.now()}-${index++}`, source);
      const figure = node("figure");
      figure.className = "mermaid-diagram";
      figure.innerHTML = svg;
      block.replaceWith(figure);
    } catch {
      block.dataset.mermaidFailed = "";  // 코드 블록 그대로 둠
    }
  }
}

function docView(row) {
  const key = `${language}:${row.id}:${row.html.length}`;
  if (docViews.has(key)) return docViews.get(key);
  const view = node("article");
  view.className = "doc-view";
  view.innerHTML = row.html;
  view.addEventListener("click", event => {
    const link = event.target.closest("a[data-doc], a[data-anchor]");
    if (!link) return;
    event.preventDefault();
    const scroll = () => link.dataset.anchor && document.getElementById(link.dataset.anchor)?.scrollIntoView({block: "start"});
    const target = link.dataset.doc;
    if (target && target !== row.id && states.docs.data?.rows.some(item => item.id === target)) {
      const section = states.docs.data.rows.find(item => item.id === target).section;
      if (section) openSections.add(section);
      states.docs.selected = target;
      topNav.save();
      renderRows(states.docs, false);
      renderDetail();
      requestAnimationFrame(() => {
        const anchor = link.dataset.anchor && document.getElementById(link.dataset.anchor);
        if (anchor) anchor.scrollIntoView({block: "start"});
        else ui.detail.scrollTop = 0;
      });
    } else {
      scroll();
    }
  });
  if (view.querySelector("pre[data-mermaid]")) renderMermaid(view);
  docViews.set(key, view);
  return view;
}

function focusRow(id, previous) {
  const row = [...ui.rows.children].find(el => el.dataset.id === id);
  // Enter on a dispatcher preview must not jump to the worker after a poll.
  const action = row && previous && [...row.querySelectorAll(".task-summary button")].find(b => b.className === previous.className);
  (action || row?.querySelector("button, select") || ui.search).focus({preventScroll: true});
}

// The pane has its own place, so only the row has to be in view.
function revealTask(id) {
  requestAnimationFrame(() => {
    if (!taskList()) return;
    [...ui.rows.children].find(el => el.dataset.id === id)?.scrollIntoView({block: "nearest"});
  });
}

function sessionDetails(row) {
  const session = row.session;
  const tags = ui["session-tags"];
  const worktrees = ui["session-worktrees"];
  const same = session && tags.dataset.sessionId === row.id;
  const open = new Set(same ? [...ui.detail.querySelectorAll("details[open]")].map(section => section.id) : []);
  const focused = same && document.activeElement.closest("summary")?.parentElement.id;
  tags.dataset.sessionId = session ? row.id : "";
  tags.replaceChildren();
  worktrees.replaceChildren();
  tags.hidden = !session?.tags.length;
  worktrees.hidden = !session || !(session.worktrees.worked.length || session.worktrees.looked.length);
  if (!session) return;

  const fold = (id, label, content) => {
    const details = node("details");
    details.id = id;
    details.open = open.has(id);
    details.append(node("summary", label), content);
    return details;
  };
  const chips = entries => {
    const list = node("ul");
    list.className = "session-tag-list";
    for (const [name, automatic] of entries) {
      const chip = node("li", "#" + name);
      if (automatic) chip.className = "automatic-tag";
      list.append(chip);
    }
    return list;
  };
  const pinned = session.tags.filter(([, automatic]) => !automatic).slice(0, 5);
  const rest = session.tags.filter(entry => !pinned.includes(entry));
  if (session.tags.length) {
    tags.append(node("span", words().sessionTags), chips(pinned));
    if (rest.length) {
      const more = fold("session-more-tags", `+${rest.length}`, chips(rest));
      more.firstChild.setAttribute("aria-label", `${words().sessionTags} +${rest.length}`);
      tags.append(more);
    }
  }

  const groups = entries => {
    const folders = new Map();
    for (const [repo, path] of entries) {
      if (!folders.has(repo)) folders.set(repo, []);
      folders.get(repo).push(path);
    }
    const list = node("div");
    list.className = "session-tree-groups";
    for (const [repo, paths] of folders) {
      const group = node("div");
      const items = node("ul");
      paths.forEach(path => items.append(node("li", path)));
      group.append(node("h4", repo || words().otherRepo), items);
      list.append(group);
    }
    return list;
  };
  const {worked, looked} = session.worktrees;
  if (worked.length) {
    worktrees.append(node("h3", words().workedTrees), groups(worked.slice(0, 3)));
    if (worked.length > 3) worktrees.append(fold("session-more-worked", words().moreWorkedTrees(worked.length - 3), groups(worked.slice(3))));
  }
  if (looked.length) worktrees.append(fold("session-looked", words().lookedTrees(looked.length), groups(looked)));
  if (focused) element(focused)?.firstChild.focus({preventScroll: true});
}

function threadDetails(row) {
  renderMessage(row);
  const steps = active === "messages" ? row.thread || [] : [];
  ui.thread.hidden = !steps.length;
  ui["thread-title"].textContent = words().flow;
  const focused = ui.thread.contains(document.activeElement) ? document.activeElement.dataset.id : null;
  const listed = new Set((states.messages.data?.rows || []).map(item => item.id));
  ui["thread-steps"].replaceChildren(...steps.map(([id, depth, when, label, route, subject]) => {
    const item = node("li");
    item.style.setProperty("--depth", Math.min(depth, 4));
    const current = id === row.id;
    item.dataset.current = String(current);
    const head = node("span", `${label} · ${route}`);
    head.className = "thread-head";
    const time = node("time", when.slice(5, 16));
    time.title = when;
    const text = subject || (current ? words().thisMessage : "");
    let title = node("span", text);
    if (!current && listed.has(id)) {
      title = node("button", text || `#${id}`);
      title.type = "button";
      title.dataset.id = id;
      title.addEventListener("click", () => chooseRow(id));
    }
    title.classList.add("thread-subject");
    if (current) item.setAttribute("aria-current", "true");
    item.append(time, head, title);
    return item;
  }));
  if (focused) ui["thread-steps"].querySelector(`[data-id="${CSS.escape(focused)}"]`)?.focus({preventScroll: true});
}

// The list opened the chat of the recipient, so the message that was clicked could not be read anywhere.
const messageTexts = new Map();
const inLanguage = (ko, en) => language === "ko" ? ko : en;
const memoFact = (row, ko, en) => row.facts.find(([label]) => label === inLanguage(ko, en))?.[1] || "";
async function renderMessage(row) {
  const box = element("message-text");
  if (active === "memos") {  // what was written comes first; when and where it belongs take one line
    const [state, , work, when] = row.cells;
    const head = node("p", [state, when, memoFact(row, "정확한 시각", "Exact time"), work].filter(Boolean).join(" · "));
    head.className = "message-route";
    const text = memoFact(row, "내용", "Content");
    const body = node("p", text || inLanguage("적은 내용이 더 없습니다.", "Nothing else was written."));
    body.className = text ? "message-body" : "message-note";
    delete box.dataset.id;
    box.hidden = false;
    box.replaceChildren(head, body);
    return;
  }
  const shown = active === "messages" && personal;
  box.hidden = !shown;
  if (!shown) return;
  const draw = said => {
    const head = node("p", [row.cells[2], row.cells[4]].filter(Boolean).join(" · "));
    head.className = "message-route";
    const body = node("p", said?.text || (said?.error ? words().offline : said ? words().messageHidden : words().loading));
    body.className = said?.text ? "message-body" : "message-note";
    box.replaceChildren(head, body);
  };
  const known = messageTexts.get(row.id);
  if (box.dataset.id === row.id && box.dataset.known === String(Boolean(known))) return;
  box.dataset.id = row.id;
  box.dataset.known = String(Boolean(known));
  draw(known);
  if (known) return;
  let said;
  try {
    const response = await fetch(`/api/messages/${encodeURIComponent(row.id)}`, {headers: apiHeaders(true), cache: "no-store"});
    said = response.ok ? await response.json() : {error: true};
  } catch {
    said = {error: true};
  }
  if (!said.error) {
    messageTexts.set(row.id, said);
    if (messageTexts.size > 100) messageTexts.delete(messageTexts.keys().next().value);
  }
  if (box.dataset.id !== row.id) return;
  box.dataset.known = String(!said.error);
  draw(said);
}

// TUI 의 g 와 같음: 웹 서버가 도는 컴퓨터의 herdr·Orca·cmux 탭으로 포커스 이동
function sessionFocusButton(id) {
  const button = node("button", words().focusSession);
  button.type = "button";
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      const {ok, result} = await postWrite(`/api/sessions/${encodeURIComponent(id)}/focus`, {}, crypto.randomUUID());
      button.title = ok ? result.message : words()[result.error] || words().focusFailed;
    } catch {
      button.title = words().focusFailed;
    }
    button.textContent = button.title;
    setTimeout(() => { button.textContent = words().focusSession; button.disabled = false; }, 3000);
  });
  return button;
}

function renderDetail() {
  let row = chosen(states[active]);
  const chat = element("response-chat");
  chat.hidden = active !== "responses" || !row?.message?.to;
  chat.textContent = words().openChat;
  chat.onclick = () => {
    if (personal && row.dispatcher) openView("dispatcher");
    else if (personal && row.binding?.task) openView("tasks", String(row.binding.task));
    else openView("sessions", (row.managed ? "codex:" : "") + row.message.to);
  };
  if (row && isDispatcher(row)) {
    states.sessions.selected = null;
    row = null;
    dispatcher.resume(true);
  }
  ui.detail.hidden = !row;
  placePane(row);
  const worker = Boolean(personal && row && (active === "sessions" ||
    (["tasks","responses"].includes(active) && (row.ask || row.message?.to))));
  document.body.classList.toggle("worker-open", worker && !taskList());
  document.body.classList.toggle("task-open", worker && taskList());
  const previous = ui.detail.dataset.workerTask;
  const taskId = taskList() && row ? row.id : "";
  ui.detail.dataset.workerTask = taskId;
  ui.detail.classList.toggle("no-talk", Boolean(taskList() && row && !row.message?.to));  // nobody to talk to: show what is known
  if (active === "tasks" && previous !== taskId && (taskId || previous)) revealTask(taskId || previous);
  const more = element("session-info");
  const menu = element("task-more");
  menu.hidden = !(taskList() && worker);
  if (menu.hidden || previous !== taskId) menu.open = false;
  menu.querySelector("summary").setAttribute("aria-label", language === "ko" ? "할 일 메뉴" : "Task actions");
  if (menu.hidden && menu.contains(more)) element("task-direct").before(element("desk-pin"), more);
  if (!menu.hidden && !menu.contains(more)) menu.querySelector("div").append(element("desk-pin"), more);
  more.hidden = !worker;
  more.setAttribute("aria-expanded", String(worker && Boolean(states[active].info)));
  more.textContent = menu.hidden ? (language === "ko" ? "정보" : "Info") : taskInfoLabel();
  placeDetail();
  conversation.render(personal && row?.dispatchQuestion ? null : row);
  dispatcher.bind(row?.dispatcher ? null : row);
  if (previous !== taskId) refreshTaskSummaries();
  if (!row) return;
  if (focusConversation === row.id && ["sessions","tasks","responses"].includes(active)) {
    focusConversation = null;
    if (!touchPointer.matches && !row.ask) conversation.focus();
  }
  const focusedLink = [...ui.links.children].indexOf(document.activeElement);
  const focusedReference = [...ui.references.children].indexOf(document.activeElement);
  ui["detail-title"].textContent = goalLabel(row) ? goalLabel(row) + " " + goalNames(row) + " · " + rowTitle(row) : rowTitle(row);
  const externalLinks = (row.references || []).map(([label, href]) => {
    const link = node("a", label + " ↗");
    link.href = href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
  });
  const internalLinks = row.links.flatMap(([view, id, label]) => {
    if (worker && active === "tasks" && view === "sessions" && id === row.message?.to) return [];
    const button = node("button", "↗ " + label);
    button.type = "button";
    button.addEventListener("click", () => openView(view, id));
    // 작업: 세션 이동 옆에 메시지 (할 일 탭과 같은 보내기 창)
    return active === "work" && view === "sessions" && writable ? [button, taskMessageButton({to: id})] : [button];
  });
  const relatedView = ["sessions", "work", "events"].includes(active);
  const focusButton = active === "sessions" && writable && row.session ? sessionFocusButton(row.id) : null;
  ui.references.replaceChildren(...[focusButton].filter(Boolean), ...externalLinks, ...(relatedView ? internalLinks : []));
  ui.references.hidden = !ui.references.children.length;
  const task = active === "tasks";
  const editState = ui["edit-task-state"];
  const quick = ui["task-quick-done"];
  const quickStatus = ui["task-quick-status"];
  const editItem = ui["edit-item"];
  const focusedAction = [editState, quick, editItem].includes(document.activeElement) ? document.activeElement : null;
  const progress = task && quickTaskDone?.id === row.id ? quickTaskDone : null;
  editState.hidden = !writable || !task || !row.stateEdit;
  editState.disabled = Boolean(progress?.pending);
  editState.textContent = "✎";
  editState.title = words().editTaskState;
  editState.setAttribute("aria-label", editState.title);
  quick.hidden = editState.hidden || ["done", "failed", "declined"].includes(row.state);
  quick.disabled = Boolean(quickTaskDone?.pending);
  quick.textContent = "✓ " + words().stateLabels.done;
  quick.setAttribute("aria-label", words().taskDone);
  quickStatus.hidden = !progress;
  quickStatus.textContent = progress ? words()[progress.error || "saving"] || words().saveFailed : "";
  ui["edit-item"].hidden = !writable || !row.edit;
  editItem.textContent = task ? "✎" : active === "sessions" ? words().compose : words().edit;
  editItem.title = task ? words().editTags : editItem.textContent;
  editItem.setAttribute("aria-label", editItem.title);
  editItem.classList.toggle("task-edit-icon", task);
  if (focusedReference >= 0) (ui.references.children[focusedReference] || ui.close).focus({preventScroll: true});
  // The text and the flow of a message, and the text of a memo, are what a person opened the row for.
  const message = active === "messages" && personal, memo = active === "memos";
  const fields = memo ? [] : states[active].data.columns.map((label, i) => [label, row.cells[i]])
    .filter(([label, value], i) => label && value && i !== keyColumn[active] && !(message && i !== 3));
  ui.facts.classList.toggle("session-facts", Boolean(row.session));
  if (goalLabel(row)) {
    fields.push([words().sessionRole, goalLabel(row) + " " + goalNames(row)]);
  } else if (row.session?.role) {
    fields.push([words().sessionRole, row.session.role === "dispatcher" ? words().dispatcherRole : row.session.role]);
  }
  const tagLabel = words().taskDetailTags;
  const facts = task ? row.facts.filter(([label]) => label !== tagLabel)
    : memo ? row.facts.filter(([, value]) => ![memoFact(row, "내용", "Content"), memoFact(row, "정확한 시각", "Exact time")].includes(value))
    : row.facts;
  const moreFacts = element("more-facts");
  moreFacts.hidden = !message;
  moreFacts.querySelector("summary").textContent = inLanguage("전달 정보", "Delivery");
  if (message && !moreFacts.contains(ui.facts)) moreFacts.append(ui.facts);
  if (!message && moreFacts.contains(ui.facts)) moreFacts.before(ui.facts);
  if (!task) ui.facts.before(editItem);
  if (message) element("message-text").after(ui.thread);
  else moreFacts.after(ui.thread);
  if (task) fields.splice(1, 0, [tagLabel, row.facts.find(([label]) => label === tagLabel)?.[1] || words().noTags]);
  ui.facts.replaceChildren(...[...fields, ...facts].filter(([, value]) => value)
    .flatMap(([label, value]) => {
      const dd = node("dd", value);
      if (task && (label === states.tasks.data.columns[0] || label === tagLabel)) {
        dd.className = "task-detail-value";
        if (label === tagLabel) dd.append(editItem);
        else dd.append(editState, quick, quickStatus);
      }
      const pair = [node("dt", label), dd];
      if (!row.session) return pair;
      const field = node("div");
      field.append(...pair);
      return field;
    }));
  if (focusedAction && !focusedAction.hidden && !focusedAction.disabled) focusedAction.focus({preventScroll: true});
  sessionDetails(row);
  threadDetails(row);
  const doc = active === "docs" && row.html != null ? docView(row) : null;
  if (personal && row.dispatchQuestion) {
    const origin = node("button", language === "ko" ? "디스패처 문답 보기" : "Open dispatcher Q&A");
    origin.id = "dispatch-origin";
    origin.onclick = () => dispatchHistory.open({id:row.dispatchAnswer || row.dispatchQuestion});
    internalLinks.unshift(origin);
  }
  ui.links.replaceChildren(...[...(relatedView ? [] : internalLinks), doc].filter(Boolean));
  if (focusedLink >= 0) (ui.links.children[focusedLink] || ui.close).focus({preventScroll: true});
  if (paneList()) openPane(row);
}

/* The detail is a pane in three of the lists, and part of the page in the others. */
let paneRow = null;  // the row in the open pane
function placePane(row) {
  const on = paneList(), body = element("detail-body"), talk = element("conversation"), requests = element("reply-requests");
  ui.detail.classList.toggle("side-pane", on);
  ui.detail.classList.toggle("sticks", on);
  // In the pane the keyboard goes from the text to the question and the message box, in the order that they are seen.
  requests.classList.toggle("requests", on);
  if (on !== (body.nextElementSibling === talk)) {
    if (on) talk.before(body);
    else talk.after(body);
    if (on) element("reply-latest").after(requests);
    else talk.prepend(requests);
  }
  const open = on && Boolean(row);
  document.body.classList.toggle("pane-open", open);
  if (!open && paneRow != null) {
    paneRow = null;
    listPane.closed();
    ui.detail.hidden = !row;
  }
  const line = element("detail-line"), owner = element("detail-owner");
  line.hidden = owner.hidden = !(open && active === "tasks");
  if (line.hidden) return;
  const state = taskState(row), what = node("span", (stateText(row) || row.cells[0]) + " " + row.cells[1]);
  what.className = state === "working" ? "live" : state === "idle" && row.answered !== "ok" ? "halt" : "";
  // The first part of the reason says how long it has waited: "Reply question waiting 38m · …"
  line.replaceChildren(what, node("time", row.reason?.split(" · ")[0].replace(/^⚠ /, "") || row.cells[4]));
  owner.textContent = row.cells[3];
  owner.hidden = !row.cells[3] || row.cells[3] === rowTitle(row);
}
function openPane(row) {
  const fresh = paneRow !== active + ":" + row.id;
  paneRow = active + ":" + row.id;
  ui.detail.style.setProperty("--pane-top", document.querySelector("main").offsetTop + 8 + "px");
  if (fresh) listPane.open(true);
  else listPane.fit();
}

function renderTaskStates(state) {
  const group = ui["task-states"];
  group.hidden = active !== "tasks";
  if (group.hidden) return;
  group.setAttribute("aria-label", words().taskStates);
  const focused = document.activeElement?.dataset.taskState;
  const rows = listRows(state);
  const counts = new Map(primaryTaskStates.map(key => [key, rows.filter(row => taskMatches(row, key)).length]));
  const buttons = primaryTaskStates.map(key => {
    const button = node("button", words().stateLabels[key]);
    button.type = "button";
    button.dataset.taskState = key;
    button.hidden = Boolean(personal && key && state.data && !counts.get(key) && state.status !== key);
    button.dataset.attention = String(["waiting-user", "quiet"].includes(key) && counts.get(key) > 0);
    button.setAttribute("aria-pressed", String(key === state.status));
    if (state.data) {
      button.append(node("span", (counts.get(key) || 0).toLocaleString(language)));
    }
    button.addEventListener("click", () => {
      state.status = key;
      for (const option of buttons) {
        option.setAttribute("aria-pressed", String(option === button));
        if (personal && option.dataset.taskState && !counts.get(option.dataset.taskState)) option.hidden = option !== button;
      }
      applyFilter(state);
    });
    return button;
  });
  group.replaceChildren(...buttons);
  if (focused != null) buttons.find(button => button.dataset.taskState === focused)?.focus({preventScroll: true});
}

function renderReport(periods) {
  ui.report.replaceChildren(...periods.map(({title, dates, metrics}) => {
    const period = node("section");
    const date = node("p", dates);
    date.className = "period-dates";
    const list = node("dl");
    for (const [label, value] of metrics) {
      const metric = node("div");
      metric.append(node("dt", label), node("dd", value.toLocaleString(language)));
      list.append(metric);
    }
    period.append(node("h2", title), date, list);
    return period;
  }));
}

function renderNews(rows, counts) {
  const box = element("watch-news");
  box.hidden = !rows;
  if (!rows) return box.replaceChildren();
  const labels = language === "ko" ? ["소식함", "긴급", "업무", "요약 전", "무시", "요약 못 함"] :
    ["News", "Urgent", "Work", "Pending", "Ignored", "Could not summarize"];
  const categories = ["urgent", "work", "pending", "ignore", "failed"];
  const total = Object.values(counts).reduce((a, b) => a + b, 0);
  const title = [labels[0] + " " + total, ...categories.map((c, i) => labels[i + 1] + " " + (counts[c] || 0))];
  if (total > rows.length) title.push(language === "ko" ? "최근 " + rows.length + "건" : "Latest " + rows.length);
  box.replaceChildren(node("summary", title.join(" · ")));
  categories.forEach((category, i) => {
    for (const row of rows.filter(r => r.category === category)) {
      if (!row.url.startsWith("https://")) continue;
      const link = node("a", labels[i + 1] + " · " + (row.summary || row.url) + " ↗");
      link.href = row.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      box.append(link);
    }
  });
}

function render() {
  const state = states[active];
  document.documentElement.lang = language;
  document.title = (responseCount + ownActions ? `(${responseCount + ownActions}) ` : "") + "stoner top";
  renderSectionToggle();
  // 정리(AI) 는 할 일·작업·세션 화면의 도구 (버튼 하나·백그라운드 작업 하나를 같이 씀)
  const clean = element("clean-open");
  if (clean) clean.hidden = !writable || !["tasks", "board", "work", "sessions"].includes(active);
  const finished = element("finished-open");
  if (finished) finished.hidden = !personal || !["tasks", "board", "work", "sessions"].includes(active);
  ui.heading.textContent = words().views[views.indexOf(active)];
  if (["tasks", "board"].includes(active) && state.data?.counts) {
    const counts = state.data.counts;
    const summary = node("small", inLanguage("미완료 " + counts.open, counts.open + " open"));
    summary.className = "task-total";
    summary.title = ["working", "idle", "waiting-user", "review", "backlog"].map(key =>
      (words().stateLabels[key === "review" ? "to-review" : key]) + " " + counts[key]).join(" · ");
    ui.heading.append(summary);
  }
  const goals = element("show-goals");
  const goalCount = active === "tasks" ? state.data?.goalCount : active === "board" ? state.data?.goals.length : 0;
  goals.hidden = !goalCount;
  if (!goals.hidden) {
    goals.textContent = words().goals + " " + goalCount + " ›";
    goals.title = language === "ko" ? "목표 담당 세션과 작업자 보기" : "View goal leads and workers";
  }
  if (active === "sessions" && state.data?.goals?.length) {
    ui.heading.append(node("small", words().goals + " " + state.data.goals.length));
  }
  ui.views.setAttribute("aria-label", words().navigation);
  ui.search.placeholder = personal && active === "sessions" ? (language === "ko" ? "세션 검색" : "Find a session") : words().search;
  ui.search.setAttribute("aria-label", words().search);
  renderNews(active === "tasks" && state.data?.news, state.data?.newsCounts);
  const isMessageView = active === "messages";
  const isTaskView = active === "tasks";
  ui.filter.setAttribute("aria-label", isMessageView ? words().delivery : isTaskView ? words().taskTag : words().filter);
  renderTaskStates(state);
  ui.audience.setAttribute("aria-label", words().audience);
  ui.stone.setAttribute("aria-label", words().stone);
  ui.references.setAttribute("aria-label", words().references);
  ui.close.setAttribute("aria-label", words().close);
  renderAnswered();
  const own = element("own-actions");
  const ownCount = active === "responses" && state.data?.ownActions || 0;
  own.hidden = !ownCount;
  own.textContent = language === "ko" ? `답할 창 없이 직접 할 일 ${ownCount}건은 할 일에서 보기 ›` :
    `${ownCount} to do yourself, with no prompt to answer. View in Tasks ›`;
  // A list that ends without a word reads as "there is nothing older".
  const reach = element("list-reach");
  reach.hidden = !personal || active !== "messages" || !state.data;
  reach.textContent = language === "ko" ? "최근 메시지 50건까지 보입니다. 지난 질문과 답 찾기 ›" : "Shows the latest 50 messages. Search earlier questions and answers ›";
  reach.onclick = () => dispatchHistory.open({filter:"all"});
  for (const button of ui.views.querySelectorAll("button[data-view]")) {
    const view = button.dataset.view;
    button.textContent = words().views[views.indexOf(view)];
    if (view === "responses" && responseCount + ownActions) {
      button.append(node("small", String(responseCount + ownActions)));
    }
    button.setAttribute("aria-current", String(view === (active === "board" ? "tasks" : active)));
  }
  if (personal) labelTools();

  const archive = element("dispatcher-archive");
  archive.hidden = !personal || !["messages", "memos"].includes(active);
  archive.textContent = active === "memos" ? (language === "ko" ? "메모한 답변" : "Saved replies") :
    (language === "ko" ? "디스패처 문답" : "Dispatcher Q&A");
  archive.onclick = () => dispatchHistory.open({filter:active === "memos" ? "saved" : "all"});
  ui["new-item"].hidden = !writable || !["memos", "messages", "settings"].includes(active);
  ui["new-item"].textContent = active === "memos" ? words().newMemo : active === "settings" ? words().editJson : words().compose;
  const isReport = active === "report", isBoard = active === "board";
  renderWeekly();
  renderReceipt();
  ui.results.dataset.view = active;
  ui.results.hidden = isReport || isBoard;
  ui.controls.hidden = isReport;
  ui.report.hidden = !isReport;
  document.body.dataset.page = active;
  dispatcher.render();
  if (!paneList()) placePane(null);
  board.render(isBoard ? state.data : null);
  ui.search.hidden = isBoard;
  if (isReport || isBoard) {
    dispatcher.bind(null);
    document.body.classList.remove("worker-open", "task-open");
    ui.detail.hidden = true;
    if (!board.chatting()) conversation.render();
    placeDetail();
    if (isReport) renderReport(state.data?.periods || []);
    else ui.audience.hidden = ui.filter.hidden = true;
    return;
  }

  const audienceOptions = [["", words().everyone], ["user", words().user], ["agent", words().agent]];
  ui.audience.replaceChildren(...audienceOptions.map(([value, label]) => {
    const option = node("option", label);
    option.value = value;
    return option;
  }));
  ui.audience.value = state.audience;
  ui.audience.hidden = !isMessageView || !state.data;
  const all = node("option", isMessageView ? words().everyStatus : isTaskView ? words().allTags : words().all);
  all.value = "";
  const options = [...new Set(listRows(state).flatMap(row => row.filters).filter(Boolean))];
  if (state.filter && !options.includes(state.filter)) options.push(state.filter);
  ui.filter.replaceChildren(all, ...options.map(label => node("option", label)));
  ui.filter.value = state.filter;
  ui.filter.hidden = options.length === 0;
  const headers = node("tr");
  for (const label of state.data?.columns || []) {
    const th = node("th", label);
    th.scope = "col";
    headers.append(th);
  }
  ui.headers.replaceChildren(headers);
  renderRows(state);
  renderDetail();
}

async function poll() {
  if (document.hidden || authFailed || inFlight) return;
  clearTimeout(timer);  // A call outside the schedule replaces it instead of adding another.
  const view = active;
  const state = states[view];
  const request = new AbortController();
  inFlight = request;
  let reachedServer = false;
  try {
    if (personal) dispatcher.pull();
    const response = await fetch(`/api/${view}?since=${state.data?.revision || ""}`, {
      headers: apiHeaders(true), cache: "no-store", signal: request.signal
    });
    reachedServer = true;
    replaced = response.headers.has("X-Stoner-Retired");
    if (request.signal.aborted) return;
    if (response.status === 401) {
      authFailed = true;
      status("auth", true);
      return;
    }
    if (!response.ok) {
      const {error} = await response.json().catch(() => ({}));
      if (!request.signal.aborted) {
        serverNotice(!(replaced && error === "schema"));
        status(["missing", "schema"].includes(error) ? error : state.data ? "unavailable" : "noData", true);
      }
      return;
    }
    if (response.status === 204 && personal && ["sessions","tasks","board"].includes(view)) (view === "board" ? board : conversation).refresh();
    if (response.status !== 204) {
      const data = await response.json();
      if (request.signal.aborted) return;
      if (taskList()) dispatchInbox.observeTasks(state.data?.previews, data.previews);
      const opened = chosen(state);
      state.data = data;
      responseCount = data.responseCount ?? responseCount;
      ownActions = data.ownActions ?? ownActions;
      language = data.lang;
      if (view === "responses") {
        conversation.reconcileResponses(data.rows);
        if (state.selected && !chosen(state)) {
          if (performance.now() - noticedAt > 3000) responseNotice([opened && rowTitle(opened), words().responseClosed].filter(Boolean).join(" · "));
          state.selected = null;
          cameBack();
        }
      }
      if (document.documentElement.dataset.palette !== data.palette) {
        document.documentElement.dataset.palette = data.palette;
        paintFavicon();
      }
      render();
    }
    if (state.selected && !chosen(state) && state.linkedRef !== state.selected && ["tasks", "sessions", "work", "memos"].includes(view)) {
      const selected = state.selected;
      const linked = await fetch(`/api/linked/${view}/${encodeURIComponent(selected)}`, {
        headers: apiHeaders(true), cache: "no-store", signal: request.signal
      });
      if (request.signal.aborted) return;
      if (linked.ok) {
        const row = await linked.json();
        if (request.signal.aborted) return;
        if (state.selected === selected) {
          state.linked = row;
          if (taskList()) render();
          else renderDetail();
        }
      } else if (linked.status === 404) {
        state.linkedRef = selected;
      }
    }
    rememberToken();
    serverNotice(true);
    status(state.selected && !chosen(state) ? "outside" : "live");
    const checked = new Date();
    ui.updated.dateTime = checked.toISOString();
    ui.updated.textContent = checked.toLocaleTimeString(language);
  } catch {
    if (!request.signal.aborted) {
      status(!reachedServer ? "lost" : state.data ? "unavailable" : "noData", true);
      if (!reachedServer) serverNotice(false);
    }
  } finally {
    if (inFlight === request) {
      inFlight = null;
      timer = null;
      if (!document.hidden && !authFailed && !(replaced && !unsent())) timer = setTimeout(poll, Math.min(interval * 1000, (dispatcher.catchingUp() || conversation.catchingUp() || followingAnswers()) ? 1500 : 2 ** 31 - 1));
    }
  }
}

// 탭 파비콘: 머리의 돌 SVG 를 지금 팔레트 색으로 칠해 data: URL 로 (탭 아이콘은 CSS 변수를 못 읽음)
function paintFavicon() {
  const svg = ui.stone.querySelector("svg");
  if (!svg) return;
  const style = getComputedStyle(document.documentElement);
  const markup = svg.outerHTML.replace(' aria-hidden="true"', ' xmlns="http://www.w3.org/2000/svg"')
    .replaceAll("var(--accent)", style.getPropertyValue("--accent").trim())
    .replaceAll("var(--surface)", style.getPropertyValue("--surface").trim());
  element("favicon").href = "data:image/svg+xml," + encodeURIComponent(markup);
}

function stopPolling() {
  clearTimeout(timer);
  inFlight?.abort();
  inFlight = null;
}

function openView(view, id) {
  if (view === "dispatcher") return dispatcher.show();
  if (!views.includes(view)) return;
  stopPolling();
  dispatcher.leave();
  active = view;
  const state = states[view];
  if (id != null) {
    Object.assign(state, {selected:id, info:false, source:"all"});
    state.linked = null;
    state.linkedRef = null;
    if (view === "tasks" && !visibleRows(state).some(row => row.id === id)) {
      Object.assign(state, {search:"", filter:"", status:""});
    }
  }
  ui.search.value = state.search;
  focusConversation = personal && ["sessions","tasks","responses"].includes(view) ? id : null;
  render();
  topNav.save();
  if (active === "report") {
    refreshWeekly();
    refreshReceipt();
  }
  if (id != null && !(personal && ["sessions","tasks"].includes(view))) (chosen(state) ? ui.close : ui.search).focus({preventScroll: true});
  if (!state.data && !authFailed) status("loading");
  poll();
}

element("own-actions").onclick = () => {
  Object.assign(states.tasks, {selected:null, search:"", filter:"", status:"waiting-user", info:false});
  openView("tasks");
  ui.heading.tabIndex = -1;  // 누른 버튼이 사라지므로 초점을 제목으로
  ui.heading.focus({preventScroll:true});
};
element("show-goals").onclick = () => {
  Object.assign(states.sessions, {selected:null, search:"", filter:"", info:false});
  openView("sessions");
  ui.heading.tabIndex = -1;
  ui.heading.focus({preventScroll:true});
  ui.heading.scrollIntoView({block:"nearest"});
};

// Keep infrequent tools and unassigned sessions accessible without a second row of tabs.
const moreViews = node("details"), moreLabel = node("summary"), moreTools = node("div");
moreViews.id = "more-views";
moreViews.append(moreLabel, moreTools);
function labelTools() {
  const current = moreViews.querySelector('[aria-current="true"]');
  moreLabel.textContent = current?.textContent || (language === "ko" ? "더보기" : "More");
  moreLabel.classList.toggle("current", Boolean(current));
}
views.filter(view => view !== "board").forEach(view => {
  const button = node("button");
  button.type = "button";
  button.dataset.view = view;
  if (view === "report") button.classList.add("report-nav");
  button.addEventListener("click", () => {
    moreViews.open = false;
    openView(view === "tasks" ? board.home() : view);
    if (moreTools.contains(button)) moreLabel.focus({preventScroll:true});
  });
  const secondary = personal && !["tasks","responses","messages","memos"].includes(view);
  (secondary ? moreTools : ui.views).append(button);
});
if (personal) {
  moreTools.append(element("pair-browser"));
  ui.views.append(moreViews);
  const narrow = matchMedia("(max-width: 430px)");
  const memos = ui.views.querySelector('[data-view="memos"]');
  function fitViews() {
    if (narrow.matches) moreTools.prepend(memos);
    else moreViews.before(memos);
    labelTools();
  }
  narrow.addEventListener("change", fitViews);
  fitViews();
  document.addEventListener("click", event => {
    if (!moreViews.contains(event.target) || event.target === element("pair-browser")) moreViews.open = false;
  });
  moreViews.addEventListener("focusout", event => {
    if (event.relatedTarget && !moreViews.contains(event.relatedTarget)) moreViews.open = false;
  });
}
ui.search.addEventListener("input", () => {
  const state = states[active];
  state.search = ui.search.value;
  if (taskList()) return applyFilter(state, "list");
  renderRows(state);
  topNav.save("list");
});
// An empty list says what belongs here, or that a filter hides it.
function emptyNews(text) {  // write only a change, so that a refresh is not read out again
  if (ui["empty-news"].textContent !== text) ui["empty-news"].textContent = text;
}
function renderEmpty(state, rows) {
  ui.empty.hidden = !state.data || rows.length > 0;
  if (ui.empty.hidden) {
    emptyNews("");
    return;
  }
  const filtered = Boolean(state.search.trim() || state.filter || state.audience || state.status);
  const [title, hint] = filtered ? words().noMatch :
    words().emptyViews[listRows(state).some(isDispatcher) ? "onlyDispatcher" : active] || words().noMatch;
  emptyNews(title);
  if (ui.empty.dataset.shown === title) return;  // keep the focus on the button through a refresh
  ui.empty.dataset.shown = title;
  ui.empty.replaceChildren(node("strong", title), hint);
  if (!filtered) return;
  const clear = node("button", words().clearFilters);
  clear.type = "button";
  clear.addEventListener("click", () => {
    Object.assign(states[active], {search: "", filter: "", audience: "", status: ""});
    ui.search.value = "";
    render();
    topNav.save("list");
    ui.search.focus();
  });
  ui.empty.append(clear);
}
function applyFilter(state, edit) {
  if (state.selected && !visibleRows(state).some(row => row.id === state.selected)) {
    Object.assign(state, {selected:null, info:false, source:"all"});
    dispatcher.leave();
    renderDetail();
  }
  renderRows(state);
  topNav.save(edit);
}
ui.audience.addEventListener("change", () => {
  states[active].audience = ui.audience.value;
  applyFilter(states[active]);
});
let burst;
let burstTimer;
ui.stone.addEventListener("click", () => {
  clearTimeout(burstTimer);
  burst?.remove();
  burst = node("span", "✦");
  burst.className = "stone-burst";
  burst.setAttribute("aria-hidden", "true");
  ui.stone.append(burst);
  burstTimer = setTimeout(() => burst.remove(), 580);
});
ui.filter.addEventListener("change", () => {
  states[active].filter = ui.filter.value;
  applyFilter(states[active]);
});
let editContext;
let saving = false;

function editField(name, label, control, value = "") {
  const field = node("label", label);
  control.name = name;
  control.value = value;
  field.append(control);
  ui["edit-fields"].append(field);
  return control;
}

function editSelect(choices) {
  const select = node("select");
  for (const [value, label] of choices) {
    const option = node("option", label);
    option.value = value;
    select.append(option);
  }
  return select;
}

function editError(code, detail) {
  ui["edit-error"].textContent = detail || words()[code] || words().saveFailed;
  ui["edit-error"].hidden = false;
}

function suggestions(input, {id, heading, hint, empty, recentLimit, searchText, render, onSelect, onInput}) {
  const panel = node("div");
  panel.className = "suggestions";
  panel.hidden = true;
  const header = node("p");
  header.className = "suggestions-heading";
  const list = node("div");
  list.id = id;
  list.className = "suggestion-list";
  list.setAttribute("role", "listbox");
  const emptyMessage = node("p", empty);
  emptyMessage.className = "suggestions-empty";
  panel.append(header, list, emptyMessage);
  input.closest("label").after(panel);
  input.type = "search";
  input.setAttribute("autocomplete", "off");
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-controls", id);
  input.setAttribute("aria-expanded", "false");
  let options = null, visible = [], cursor = -1;

  function close() {
    panel.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  }

  function select(option) {
    close();
    onSelect(option);
  }

  function show() {
    if (!options) return;
    const terms = input.value.trim().toLocaleLowerCase(language).split(/\s+/).filter(Boolean);
    const searching = terms.length > 0;
    visible = options.filter(option => {
      const text = searchText(option).toLocaleLowerCase(language);
      return terms.every(term => text.includes(term));
    }).slice(0, searching ? 8 : recentLimit);
    cursor = -1;
    header.replaceChildren(node("strong", searching ? words().searchResults : heading));
    if (!searching && hint) header.append(node("span", hint));
    list.replaceChildren(...visible.map((option, index) => {
      const item = node("button");
      item.type = "button";
      item.tabIndex = -1;
      item.id = `${id}-${index}`;
      item.setAttribute("role", "option");
      item.setAttribute("aria-selected", "false");
      item.append(...render(option));
      item.addEventListener("mousedown", event => event.preventDefault());
      item.addEventListener("click", () => select(option));
      return item;
    }));
    emptyMessage.hidden = visible.length > 0;
    panel.hidden = false;
    input.setAttribute("aria-expanded", "true");
    input.removeAttribute("aria-activedescendant");
  }

  input.addEventListener("focus", show);
  input.addEventListener("click", show);
  input.addEventListener("blur", event => {
    if (!panel.contains(event.relatedTarget)) close();
  });
  input.addEventListener("input", () => {
    onInput?.();
    show();
  });
  input.addEventListener("keydown", event => {
    if (event.key === "Escape" && !panel.hidden) {
      event.preventDefault();
      event.stopPropagation();
      close();
    } else if (event.key === "Enter" && !panel.hidden) {
      event.preventDefault();
      if (visible.length && (cursor >= 0 || input.value.trim())) select(visible[Math.max(cursor, 0)]);
    } else if (["ArrowDown", "ArrowUp"].includes(event.key)) {
      event.preventDefault();
      if (panel.hidden) show();
      if (!visible.length) return;
      cursor = event.key === "ArrowDown" ? (cursor + 1) % visible.length : (cursor <= 0 ? visible.length - 1 : cursor - 1);
      [...list.children].forEach((option, index) => option.setAttribute("aria-selected", String(index === cursor)));
      const activeOption = list.children[cursor];
      input.setAttribute("aria-activedescendant", activeOption.id);
      activeOption.scrollIntoView({block: "nearest"});
    }
  });
  return {
    setOptions(items) {
      const initial = options === null;
      options = items;
      if (document.activeElement === input && (initial || !panel.hidden)) show();
    },
    close
  };
}

function editTags(context) {
  const current = node("div");
  current.className = "edit-tags";
  const input = editField("tag_query", words().taskTag, node("input"));
  input.placeholder = words().addTag;
  ui["edit-fields"].append(current);
  const selected = new Set(context.data.version);
  context.tags = selected;
  const newTags = context.newTags = new Map();
  const add = node("button", "+");
  add.type = "button";
  add.className = "create-tag";
  const picker = suggestions(input, {
    id: "tag-list", heading: words().availableTags, empty: words().noTagMatch, recentLimit: 4,
    searchText: name => "#" + name, render: name => [node("strong", "#" + name)],
    onInput: updateAddButton,
    onSelect: name => {
      selected.add(name);
      input.value = "";
      renderTags();
    }
  });
  const label = input.parentElement;
  const field = node("div");
  field.className = "tag-search";
  label.before(field);
  field.append(label, add);

  function updateAddButton() {
    const name = input.value.trim().replace(/^#+/, "").toLowerCase();
    const options = states.tasks.data?.tagOptions || [];
    add.hidden = !name || [...name].length > 64 || /[\s,]/u.test(name) || selected.has(name) || options.includes(name);
    if (!add.hidden) {
      add.setAttribute("aria-label", words().newTag(name));
      add.title = words().newTag(name);
    }
    return name;
  }

  add.addEventListener("click", () => {
    const name = updateAddButton();
    if (add.hidden) return;
    const description = editField("tag_description", words().newTagDescription(name), node("input"));
    description.required = true;
    description.maxLength = 240;
    newTags.set(name, description);
    selected.add(name);
    input.value = "";
    picker.close();
    renderTags();
    description.focus();
  });

  function renderTags() {
    updateAddButton();
    picker.setOptions((states.tasks.data?.tagOptions || []).filter(name => !selected.has(name)));
    current.replaceChildren(...[...selected].sort().map(name => {
      const button = node("button", "#" + name + " ×");
      button.type = "button";
      button.setAttribute("aria-label", words().removeTag(name));
      button.addEventListener("click", () => {
        selected.delete(name);
        newTags.get(name)?.parentElement.remove();
        newTags.delete(name);
        renderTags();
        input.focus();
      });
      return button;
    }));
    if (!selected.size) current.append(node("span", words().noTags));
  }
  renderTags();
}

function recipientPicker(context) {
  const input = editField("recipient_query", words().recipient, node("input"));
  input.placeholder = words().selectSession;
  const apply = row => {
    context.recipient = row.id;
    input.value = row.title;
    ui["save-edit"].disabled = false;
  };
  const picker = suggestions(input, {
    id: "recipient-list", heading: words().recommendedSessions, hint: words().recentActivity,
    empty: words().noSessionMatch, recentLimit: 4,
    searchText: row => [row.id, row.title, row.agent, row.role].join(" "),
    render: row => [
      node("strong", row.title),
      node("small", [row.agent, row.role, row.id.slice(0, 8)].filter(Boolean).join(" · "))
    ],
    onInput: () => {
      context.recipient = null;
      ui["save-edit"].disabled = true;
    },
    onSelect: apply
  });
  return (rows, recipient) => {
    const match = rows.find(row => row.id === recipient);
    if (match) apply(match);
    picker.setOptions(rows);
    if (match) picker.close();
  };
}

// The response list owns its receipt so it remains visible after the answered row disappears.
let noticedAt = -Infinity;
const listBox = element("list");
let settledList;
// The open request ended, so the list is under a finger that was on its way to a button. It takes no press until it was seen.
function cameBack() {
  clearTimeout(settledList);
  listBox.classList.add("settling");
  settledList = setTimeout(() => listBox.classList.remove("settling"), 800);
}
listBox.addEventListener("click", event => {
  if (!listBox.classList.contains("settling")) return;
  event.preventDefault();
  event.stopPropagation();
}, true);

function responseNotice(message, body = "") {
  noticedAt = performance.now();
  const notice = element("response-notice");
  const item = node("div");
  const close = node("button", "×");
  close.type = "button";
  close.setAttribute("aria-label", words().close);
  close.onclick = () => item.remove();
  item.append(close, node("span", message));
  if (body) {
    const details = node("details");
    details.append(node("summary", language === "ko" ? "작성한 답변 보기" : "View drafted answer"), node("p", body));
    item.append(details);
  } else {
    notice.querySelector(".response-receipt")?.remove();
    item.className = "response-receipt";
  }
  notice.prepend(item);
  notice.hidden = false;
}

// What happens after an answer: sent, read, working again. It stays through a reload, and also covers terminal answers.
const answeredRows = new Map();
let justSent = [];
const answeredItems = () => {
  const known = states.responses.data?.answered || [];
  justSent = justSent.filter(item => Date.now() / 1000 - item.sentAt < 60 && !known.some(other => other.id === item.id));
  return [...justSent, ...known];
};
const followingAnswers = () => active === "responses" && answeredItems().some(
  item => ["sent", "read"].includes(item.stage) && Date.now() / 1000 - item.sentAt < 60);

function answerSent(id, title, said) {
  justSent.unshift({id, title, said, name:"", stage:"sent", sentAt:Date.now() / 1000});
  renderAnswered();
}

// What was read out, by answer. It outlives the rows, which go away with the view.
const answeredTold = new Map();

function renderAnswered() {
  const box = element("answered");
  if (active !== "responses") element("answered-news").textContent = "";
  const items = active === "responses" ? answeredItems() : [];
  const tr = (ko, en) => language === "ko" ? ko : en;
  box.setAttribute("aria-label", tr("방금 답한 일", "Just answered"));
  const says = {
    sent: () => tr("보냈습니다. 읽기를 기다리는 중", "Sent. Waiting to be read"),
    late: () => tr("아직 안 읽었습니다. 작업자 탭을 확인하세요", "Not read yet. Check the worker's tab"),
    ended: () => tr("답을 읽기 전에 세션이 끝났습니다", "The session ended before reading it"),
    read: () => tr("작업자가 답을 읽었습니다", "The worker read your answer"),
    working: ({stopped}) => stopped ? tr(`${stopped} 멈춰 있던 일이 다시 움직입니다`, `Moving again after waiting ${stopped}`) :
      tr("답을 읽고 일하는 중입니다", "Read. The worker is on it"),
    replied: () => tr("작업자가 회신했습니다", "The worker replied"),
    done: () => tr("일이 끝났습니다", "The task is finished")
  };
  const decided = {
    y: {sent: () => tr("허용을 보냈습니다. Codex 가 받았는지 확인하는 중입니다", "Allow was sent. Checking that Codex took it"),
      read: () => tr("허용했습니다. 명령이 도는 중입니다", "Allowed. The command is running"),
      working: () => tr("허용한 명령이 끝나고 계속 일하는 중입니다", "Allowed. The command ended and the work goes on"),
      done: () => tr("허용한 명령이 끝났습니다", "Allowed. The command ended"), ended: () => tr("허용한 뒤 세션이 끝났습니다", "Allowed. The session ended after that")},
    n: {sent: () => tr("거부를 보냈습니다. Codex 가 받았는지 확인하는 중입니다", "Deny was sent. Checking that Codex took it"),
      read: () => tr("거부했습니다. 작업자는 멈춰서 다음 말을 기다립니다", "Denied. The worker stopped and waits for your next word"),
      working: () => tr("거부했습니다. 작업자가 다른 방법으로 이어 갑니다", "Denied. The worker goes on another way"),
      done: () => tr("거부했습니다", "Denied"), ended: () => tr("거부했고 세션이 끝났습니다", "Denied. The session ended")}
  };
  const line = item => (item.decision ? decided[item.decision] : says)[item.stage](item);
  const news = [];
  const rows = items.map(item => {
    let row = answeredRows.get(item.id);
    if (!row) {
      row = node("button");
      row.type = "button";
      const track = node("span");
      track.className = "answered-track";
      track.setAttribute("aria-hidden", "true");
      track.append(node("i"), node("i"), node("i"));
      row.append(track, node("strong"), node("span"), node("small"), node("q"));
      answeredRows.set(item.id, row);
    }
    const [, title, said, when, answer] = row.children;
    const minutes = Math.floor((Date.now() / 1000 - item.sentAt) / 60);
    answer.hidden = !item.said;
    for (const [part, text] of [[title, item.title], [said, line(item)], [answer, item.said || ""],
      [when, minutes < 1 ? tr("방금", "just now") : tr(`${minutes}분 전`, `${minutes}m ago`)]]) {
      if (part.textContent !== text) part.textContent = text;
    }
    // Read out a new stage only, not the time that changes every minute.
    // An answer that was already there when the page opened is not news.
    const told = answeredTold.get(item.id);
    if (told ? told !== item.stage : justSent.includes(item)) news.push(item.title + ". " + line(item));
    answeredTold.set(item.id, item.stage);
    // The page draws the earlier stage first, so the step to the next one is seen.
    requestAnimationFrame(() => { row.dataset.stage = item.stage; });
    row.disabled = !item.task && !item.session;
    row.onclick = () => item.task ? openView("tasks", item.task) : openView("sessions", item.session);
    return row;
  });
  for (const id of [...answeredRows.keys()]) if (!items.some(item => item.id === id)) answeredRows.delete(id);
  // Move only what changed, so that a focused row keeps its focus.
  for (const old of [...box.children]) if (!rows.includes(old)) old.remove();
  rows.forEach((row, index) => { if (!row.isConnected) box.insertBefore(row, box.children[index] || null); });
  if (news.length) element("answered-news").textContent = news.join(" ");
  box.hidden = !rows.length;
}

const askPanels = new Map();

function dangerNote(text, about = []) {
  const warn = node("p", text);
  warn.className = "task-ask-danger";
  for (const line of about) warn.append(node("span", line));
  return warn;
}
// The kind of risk, what the command may do, and whether that can be undone (top_risk). typed: it can be allowed here, with the word.
function dangerOf(found, typed) {
  const note = dangerNote(words().askDangerSeen(found.danger), [...found.about || [], ...typed ? [words().askType] : []]);
  if (typed) note.lastChild.className = "how";
  return note;
}

// Consent to a risky command. It is for now: it must not stay armed next to Deny, or for whoever picks up the phone later.
function typedConsent(changed) {
  const typed = node("input");
  let armed;
  typed.placeholder = words().typeAllow;
  typed.setAttribute("aria-label", words().typeAllow);
  typed.autocomplete = "off";
  typed.autocapitalize = "none";
  const clear = () => { clearTimeout(armed); typed.value = ""; changed(false); };
  typed.addEventListener("input", () => {
    changed(["허용", "allow"].includes(typed.value.trim().toLowerCase()));
    clearTimeout(armed);
    if (typed.value) armed = setTimeout(clear, 60000);
  });
  return {typed, clear};
}

// Beside Deny: what to tell the agent with it. It goes out as a message after the prompt has closed (top_web_write._say_why).
function denialReason() {
  const why = node("input");
  why.className = "deny-why";
  why.maxLength = 1000;
  why.placeholder = words().denyWhy;
  why.setAttribute("aria-label", words().denyWhy);
  why.autocomplete = "off";
  const row = deny => {
    const both = node("div");
    both.className = "deny-row";
    why.onkeydown = event => {
      if (event.key !== "Enter" || event.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      if (!event.repeat) deny.click();
    };
    both.append(why, deny);
    return both;
  };
  return {row, given: () => why.value.trim() ? {why: why.value.trim()} : {}, clear: () => { why.value = ""; }};
}

function askPanel(row) {
  const {ask} = row;
  const key = JSON.stringify([language, active, row.id, row.message?.to, row.pending, row.requestRef, row.binding, row.hints, row.question, row.says, row.folder, ask,
    ask.kind === "action" && [row.stateEdit?.version, quickTaskDone?.id === row.id && quickTaskDone, Boolean(quickTaskDone?.pending)]]);
  if (askPanels.has(key)) {
    const panel = askPanels.get(key);
    if (!panel.isConnected) panel.withdraw?.();  // consent typed before the panel was closed
    const age = panel.querySelector(":scope > :is(.request-heading, .approval-head) small");
    if (age) age.textContent = row.cells[3];
    return panel;
  }
  const box = node("section");
  const paned = paneList();
  // A refresh can put a request under a finger that is already on its way down. It takes no press until it was seen.
  let settled, unread = false;
  const hold = () => {
    clearTimeout(settled);
    box.classList.add("settling");
    settled = setTimeout(() => box.classList.remove("settling"), 800);
  };
  box.settle = () => { unread = true; hold(); };
  box.screenRead = () => { if (unread) hold(); unread = false; };  // its command and its buttons are only here now
  box.addEventListener("click", event => {
    if (!box.classList.contains("settling") || !event.target.closest("button") || event.target.closest(".screen-refresh")) return;
    event.preventDefault();
    event.stopPropagation();
  }, true);
  box.className = paned ? "task-ask request" : "task-ask";
  box.tabIndex = -1;
  box.setAttribute("aria-label", words().askKinds[ask.kind] || ask.kind);
  if (writable && ask.kind === "permission" && ask.note === "codex" && ask.screen) {
    box.classList.add("permission-request");
    // The request leaves the list when its prompt has closed, and this panel with it.
    const approval = approvalPanel(ask, result => { if (active === "responses") responseNotice(rowTitle(row) + " · " + result.result); });
    box.withdraw = approval.withdraw;
    box.append(approval);
    askPanels.clear();
    askPanels.set(key, box);
    return box;
  }
  const focused = active === "responses";
  const target = focused ? rowTitle(row) : "";
  const title = node("div");
  // A permission that can be given here looks the same, whichever agent asks for it (approvalPanel).
  const permission = writable && ask.kind === "permission" && Boolean(ask.token) && !ask.note;
  if (permission) box.classList.add("permission-request", "ask-compact");
  title.className = permission ? "approval-head" : "request-heading";
  title.append(node("strong", permission ? words().permissionTitle : row.decisions ? words().decisions(row.decisions.length) : words().askKinds[ask.kind] || ask.kind));
  if (focused && row.cells[3]) title.append(node("small", row.cells[3]));
  box.append(title);
  // The tasks list shows the question in the chat below. Here it is the only place to read it.
  const question = focused && ask.kind === "reply" ? row.question : "";
  const said = [ask.tool, ask.summary || question].filter(Boolean).join(" · ");
  const background = () => {
    const original = node("details");
    original.className = "response-original";
    original.append(node("summary", words().original), node("p", question || said));
    return original;
  };
  const says = row.says && ask.kind === "permission" && node("blockquote", row.says);
  if (says) says.setAttribute("aria-label", words().saidBefore);
  if (permission && says) box.append(says);  // why, then what
  if (row.decisions) {
    const list = node("ol");
    list.className = "response-questions";
    for (const question of row.decisions) list.append(node("li", question));
    box.append(list, background());
  } else if (permission && said) {
    const command = node("div"), text = node("pre");
    command.className = "approval-summary";
    text.dir = "ltr";
    text.append(node("code", ask.summary || said));
    command.append(node("small", !ask.tool || ask.tool === "Bash" ? words().commandToRun : ask.tool), text);
    box.append(command);
  } else if (said) {
    const summary = node((row.managed || paned) && ask.kind === "permission" ? "code" : "p", said);
    box.append(summary);
    if (question && ask.summary) box.append(background());
  }
  if (says && !permission) box.append(says);
  if (row.folder && ask.kind === "permission") box.append(node("small", words().runsIn + " " + row.folder));
  if (ask.reissued) {
    const since = new Date(ask.reissued.since * 1000).toLocaleTimeString(language);
    box.append(node("p", words().askReissued(since, ask.reissued.tokens.join(", "))));
  }
  if (ask.until) box.append(node("small", words().expiresAt + " " + new Date(ask.until * 1000).toLocaleTimeString(language)));
  const status = node("span");
  status.setAttribute("role", "status");
  const controls = () => box.querySelectorAll("button, input");
  const reason = denialReason();
  let consent = null;  // the box for the word that a risky request asks for
  async function send(answer, confirm = consent?.value.trim().toLowerCase()) {
    if (!box.isConnected || box.getAttribute("aria-busy") === "true") return;
    box.setAttribute("aria-busy", "true");
    const pressed = document.activeElement, keyboard = box.contains(pressed);
    if (keyboard) box.focus({preventScroll:true});  // a disabled button drops the focus to the top of the page
    const enabled = [...controls()].filter(el => !el.disabled);
    enabled.forEach(el => { el.disabled = true; });
    status.textContent = words().saving;
    try {
      const {ok, result} = await postWrite(ask.path || `/api/tasks/${encodeURIComponent(row.id)}/answer`,
        {token: ask.token, answer, ...(answer === "n" ? reason.given() : confirm ? {confirm} : {})},
        crypto.randomUUID());
      const missed = !ok || result.answered === false;
      const why = ok ? result.result : words()[result.error] || words().saveFailed;
      status.textContent = missed ? (result.unsure ? words().answerUnsure : words().answerMissed) + " " + why : why;
      status.dataset.missed = String(missed);
      if (ok && !missed && focused && result.result) responseNotice(target + " · " + result.result);
      if (ok && box.isConnected) {
        stopPolling();
        await poll();
      }
    } catch {
      status.textContent = words().answerUnsure + " " + words().offline;
      status.dataset.missed = "true";
    }
    box.removeAttribute("aria-busy");
    enabled.forEach(el => { el.disabled = false; });
    box.withdraw?.();
    if (!keyboard || touchPointer.matches) return;
    if (box.isConnected) {
      if (document.activeElement === box) pressed.focus({preventScroll:true});
    } else if (document.activeElement === document.body && !conversation.focus()) {
      ui.heading.tabIndex = -1;
      ui.heading.focus({preventScroll:true});
    }
  }
  if (ask.note) {
    // 웹에서 못 답하는 확인: 이유를 보이고, 보기는 글로만. 회신 보기는 맡은 세션에 그 보기로 회신 (메시지)
    if (ask.danger) box.append(dangerOf(ask));
    if (ask.note === "tabMany" && !ask.screen) box.append(node("p", words().askMany));
    const elsewhere = ["tab", "tabMany"].includes(ask.note) && !ask.screen;  // read-only: there is no tab screen to open here
    const alone = ask.kind === "action" && paned && !row.message?.to;  // the button below says it all
    if (!alone && (ask.note !== "reply" || !said)) box.append(node("p", elsewhere ? words().askElsewhere : words().askNotes[ask.run ? "runHere" : ask.note] || ask.note));
    if (ask.run && personal) box.append(runRequest(ask, result => { if (focused) responseNotice(target + " · " + result); }));
    if (ask.kind === "action" && paned && writable && row.stateEdit) {  // its own work: there is nobody to answer
      const actions = node("div"), done = node("button", "✓ " + words().taskDone);
      actions.className = "task-ask-actions";
      done.type = "button";
      done.className = "task-ask-done";
      done.disabled = Boolean(quickTaskDone?.pending);
      done.onclick = () => {
        ui["task-quick-done"].click();
        ui.close.focus({preventScroll: true});  // this button is drawn again
      };
      if (quickTaskDone?.id === row.id) status.textContent = words()[quickTaskDone.error || "saving"] || words().saveFailed;
      actions.append(done, status);
      box.append(actions);
    }
    const reply = ask.note === "reply" && writable && row.message?.to ? row.message : null;
    ask.options.forEach((label, index) => {
      if (!reply) {
        box.append(node("p", `${index + 1}. ${label}`));
        return;
      }
      const hint = row.hints?.[index];
      const button = node("button", `${index + 1}. ${label}` + (hint?.recommended ? ` · ${words().recommend}` : ""));
      button.type = "button";
      button.addEventListener("click", () => conversation.suggest(label));
      box.append(button);
      if (hint?.impact) box.append(node("small", hint.impact));
    });
  } else if (!writable || !ask.token) {
    if (ask.danger) box.append(dangerOf(ask));
    box.append(node("p", words().askElsewhere));
  } else if (ask.kind === "permission") {
    if (ask.unknown) box.append(node("p", words().askUnknown));
    // 권한: 허용·거부. 위험 확인은 명령 원문을 보여 주고 '허용' 을 입력해야 허용
    if (ask.danger) box.append(dangerOf(ask, true));
    if (ask.masked) box.append(dangerNote(words().askMasked(ask.masked)));
    const actions = node("div");
    actions.className = "task-ask-actions";
    const allow = node("button", words().allow);
    const deny = node("button", (ask.cancelsTurn ? words().cancelTurn : words().deny));
    allow.type = deny.type = "button";
    allow.className = "task-ask-allow approval-once";
    deny.className = "approval-deny";
    deny.addEventListener("click", () => send("n"));
    if (ask.danger || ask.masked) {
      const {typed, clear} = typedConsent(given => { allow.disabled = !given; });
      consent = typed;
      allow.disabled = true;
      box.withdraw = clear;
      allow.addEventListener("click", () => send("y"));
      actions.append(typed);
    } else {
      allow.addEventListener("click", () => send("y"));
    }
    actions.append(allow, reason.row(deny));
    box.append(actions);
    if (row.managed && ask.repeatable) {
      const review = node("details");
      const grant = node("button", words().grantScope);
      grant.type = "button";
      grant.onclick = () => send("scope");
      review.append(node("summary", words().reviewScope), node("p", words().scopeHint), grant);
      box.append(review);
    }
  } else if (ask.danger) {
    box.append(node("p", words().permissionAtTerminal));
  } else if (ask.kind === "choice") {
    ask.options.forEach((label, index) => {
      const button = node("button", `${index + 1}. ${label}`);
      button.type = "button";
      button.addEventListener("click", () => send(String(index + 1)));
      box.append(button);
      if (ask.details?.[index]) box.append(node("small", ask.details[index]));
    });
  }
  if (focused && row.openedAt && writable) {
    const updates = node("details");
    updates.className = "response-updates";
    updates.hidden = true;
    box.append(updates);
  }
  if (writable && ask.screen) {
    const screen = screenPanel(ask, async result => {
      if (focused) responseNotice(target + " · " + result.result);
      stopPolling();
      await poll();
    });
    const withdraw = box.withdraw;
    box.withdraw = () => { withdraw?.(); screen.withdraw(); };
    box.append(screen);
    if (permission) title.append(screen.opener);  // where the request of Codex has it
  }
  box.append(status);
  askPanels.clear();
  askPanels.set(key, box);
  return box;
}

// Two separate presses. A double-click is one press: it only starts the wait again. A held key presses once, however late it repeats.
function pressTwice(button, label, sure, act) {
  let armed, pressed = 0;
  const disarm = () => {
    clearTimeout(armed);
    armed = undefined;
    button.textContent = label;
  };
  button.addEventListener("keydown", event => { if (event.repeat) event.preventDefault(); });
  button.onclick = () => {
    const quick = performance.now() - pressed < 600;
    pressed = performance.now();
    if (!armed || quick) {
      clearTimeout(armed);
      button.textContent = sure;
      armed = setTimeout(disarm, 5000);
      return;
    }
    disarm();
    act();
  };
}

// A script that waits for approval: read on demand, and denied with two presses. Approval takes two presses too, when it is turned on (top_approve).
function runRequest(ask, answered) {
  const box = node("div"), details = node("details"), body = node("div"), actions = node("div"), status = node("span");
  const deny = node("button", words().runDeny);
  box.className = "run-request";
  details.className = "response-original";
  details.append(node("summary", words().runShow), body);
  actions.className = "task-ask-actions";
  deny.type = "button";
  deny.className = "approval-deny";
  status.setAttribute("role", "status");
  details.ontoggle = async () => {
    if (!details.open) return;
    body.replaceChildren(node("p", "…"));
    try {
      const response = await fetch(ask.run, {headers: apiHeaders(true), cache: "no-store"});
      const run = await response.json();
      if (!response.ok) {
        body.replaceChildren(node("p", words()[run.error] || words().offline));
        return;
      }
      const facts = node("dl");
      for (const [key, label] of Object.entries(words().runFacts)) {
        facts.append(node("dt", label), node("dd", ["created", "expires"].includes(key) ? new Date(run[key] * 1000).toLocaleString(language) : run[key]));
      }
      body.replaceChildren(facts);
      if (!run.open) {
        body.append(node("p", words().runClosed));
        return;
      }
      body.append(node("p", run.approve ? words().runApproveCaution : words().runCaution));
      if (run.problem) {
        body.append(node("p", "⚠ " + run.problem));
        return;
      }
      const brief = node("pre", run.brief.join("\n")), script = node("pre");
      script.dir = "ltr";
      script.append(node("code", run.content));
      body.append(brief);
      if (run.masked) {
        const hidden = node("p", words().runMasked(run.masked));
        hidden.className = "run-masked";
        body.append(hidden);
      }
      body.append(node("small", words().runContent(run.lines)), script);
      if (run.approve) offerApproval(run);  // only after its content was on this screen
    } catch {
      body.replaceChildren(node("p", words().offline));
    }
  };
  // The answer names the content that was on this screen. listen refuses it when that is not what would run (top_approve).
  function offerApproval(run) {
    actions.querySelector(".approval-once")?.remove();
    box.querySelector(".run-hint")?.remove();
    const approve = node("button", words().runApprove), hint = node("small", words().runApproveHint[run.approve]);
    approve.type = "button";
    approve.className = "approval-once";
    hint.className = "run-hint";
    pressTwice(approve, words().runApprove, words().runApproveSure, async () => {
      approve.disabled = true;
      status.textContent = words().saving;
      try {
        const {ok, result} = await postWrite(ask.run + "/approve", {sha256: run.sha256}, crypto.randomUUID());
        status.textContent = ok ? result.result : words()[result.error] || words().saveFailed;
        if (ok && result.asked && run.approve === "button") answered(result.result);
        stopPolling();
        await poll();
      } catch {
        status.textContent = words().offline;
      }
      approve.disabled = false;
    });
    actions.prepend(approve);
    actions.after(hint);
  }
  pressTwice(deny, words().runDeny, words().runDenySure, async () => {
    deny.disabled = true;
    status.textContent = words().saving;
    try {
      const {ok, result} = await postWrite(ask.run + "/deny", {}, crypto.randomUUID());
      status.textContent = ok ? result.result : result.error === "conflict" ? words().runClosed : words()[result.error] || words().saveFailed;
      if (ok) answered(result.result);
      stopPolling();
      await poll();
    } catch {
      status.textContent = words().offline;
    }
    deny.disabled = false;
  });
  actions.append(deny, status);
  box.append(details, actions);
  return box;
}

// 탭 화면 그대로: 보여 준 화면의 해시를 같이 보내고, 서버가 키를 넣기 직전 다시 읽은 화면과 해시가 같을 때만 넣음
const SCREEN_OPTION = /^\s*[│┃|]?\s*(?:[❯›>]\s*)?([1-9])\.\s+(.+?)\s*[│┃|]?\s*$/;

const reviewedScreens = new Map();

// Show semantic choices only for a complete Codex run prompt identified by the server.
// A tap still submits one existing numeric key, with the original hash and wait timestamp.
function approvalPanel(ask, answered) {
  const tr = (ko, en) => language === "ko" ? ko : en;
  const box = node("div"), bar = node("div"), summary = node("div"), keys = node("div");
  const status = node("div"), raw = node("pre"), stamp = node("small"), manual = node("details");
  const review = element("approval-review");
  box.className = "tab-screen ask-compact";
  status.setAttribute("role", "status");
  raw.className = "terminal-output";
  raw.dir = "ltr";
  summary.className = "approval-summary";
  keys.className = "task-ask-actions";
  bar.className = "approval-head";
  const title = node("strong", words().permissionTitle);
  const source = node("span", "Codex");
  const originalLabel = words().showScreen;
  const button = (cls, text, onclick) => {
    const b = node("button", text);
    b.className = cls;
    b.type = "button";
    b.onclick = onclick;
    return b;
  };
  const refresh = button("screen-refresh", words().showScreen, () => load());
  const original = button("approval-original", originalLabel, () => toggleRaw(raw.hidden));
  function toggleRaw(show) {
    raw.hidden = !show;
    original.setAttribute("aria-expanded", String(show));
    original.textContent = show ? tr("탭 화면 접기", "Hide tab screen") : originalLabel;
  }
  bar.append(title, source, stamp, original, refresh);
  manual.append(node("summary", tr("직접 키 선택", "Choose a key manually")));
  box.append(bar, summary, raw, keys, manual, status);
  original.hidden = manual.hidden = raw.hidden = true;
  let view, busy = false;
  const because = denialReason();
  const {typed, clear} = typedConsent(given => { for (const el of box.querySelectorAll("[data-allows]")) el.disabled = !given; });
  box.withdraw = clear;
  // A risky command takes the same word as anywhere else. The server asks for it too (top_risk).
  const allowing = button => {
    if (view.danger || view.masked) {
      button.dataset.allows = "";
      button.disabled = true;
    }
    return button;
  };
  function usable() {
    return box.isConnected && !busy && view?.waitSince && view?.hash && ask.keys;
  }
  function invalidate() {
    view = null;
    clear();
    keys.replaceChildren();
    manual.open = false;
    manual.hidden = true;
    original.hidden = true;
    summary.replaceChildren();
    stamp.textContent = "";
    raw.textContent = "";
    toggleRaw(false);
  }
  function reviewScope() {
    if (!usable() || !view.approval?.prefix || review.open) return;
    const before = view;
    const consent = element("approval-check");
    const confirm = element("approval-confirm");
    element("approval-title").textContent = tr("반복 허용 범위 확인", "Review repeat permission");
    element("approval-warning").textContent = tr(
      "이번 실행을 허용합니다. 이후 아래 내용으로 시작하는 명령은 Codex가 다시 묻지 않을 수 있습니다. 뒤에 다른 인자가 붙을 수도 있습니다.",
      "This allows this run. Codex may skip future prompts for commands starting with the text below, including additional arguments.");
    review.querySelector("pre").textContent = before.approval.prefix;
    review.querySelector("label span").textContent = tr("이후 명령에도 적용되는 범위를 확인했습니다.", "I reviewed the scope for future commands.");
    element("approval-cancel").textContent = words().cancel;
    element("approval-cancel").onclick = () => review.close();
    consent.checked = false;
    confirm.textContent = tr("이 범위에 반복 허용", "Allow this prefix");
    confirm.disabled = true;
    consent.onchange = () => { confirm.disabled = !consent.checked; };
    confirm.onclick = () => {
      if (!review.open || !consent.checked || confirm.disabled) return;
      confirm.disabled = true;
      review.close();
      if (view === before && usable()) press("2", true);
    };
    review.onclose = () => {
      if (review.open) return;
      confirm.disabled = true;
      consent.checked = false;
      consent.onchange = confirm.onclick = null;
      review.querySelector("pre").textContent = "";
    };
    review.showModal();
    review.scrollTop = 0;
  }
  function show(result) {
    view = result;
    refresh.textContent = words().refreshScreen;
    raw.textContent = view.screen || "";
    source.textContent = ["Codex", view.terminal].filter(Boolean).join(" · ");
    if (!view.waitSince || !ask.keys || !view.screen?.trim()) {
      toggleRaw(true);
      status.textContent = tr("현재 권한 대기를 확인할 수 없습니다.", "No current permission prompt confirmed.");
      return;
    }
    const minutes = Math.max(0, Math.floor((Date.now() / 1000 - view.waitSince) / 60));
    stamp.textContent = minutes ? tr(minutes + "분 대기", "Waiting " + minutes + "m") : tr("방금 요청", "Just requested");
    const details = view.approval;
    if (!details) {
      toggleRaw(true);
      status.textContent = tr("선택지 전체를 확인하지 못했습니다. 탭 화면을 확인하세요.",
        "The full prompt could not be recognized. Review the tab screen.");
      // Retain the manual fallback without treating wrapped or partial text as a button label.
      const choices = new Set();
      for (const line of view.screen.split("\n")) {
        const option = SCREEN_OPTION.exec(line);
        if (option) choices.add(option[1]);
      }
      summary.append(...riskNotes(view));
      const controls = node("div");
      controls.className = "task-ask-actions";
      if (view.danger || view.masked) controls.append(typed);
      keys.append(button("approval-deny", words().deny, () => press("n", false)));
      for (const k of [...choices, "y","up","down","enter"]) {
        const key = button("manual-key", ({up:"↑",down:"↓",enter:"Enter"})[k] || k, () => press(k));
        controls.append(["up", "down"].includes(k) ? key : allowing(key));
      }
      manual.replaceChildren(manual.firstElementChild, controls);
      manual.hidden = false;
      return;
    }
    original.hidden = false;
    const reason = node("p", details.reason || tr("다음 명령을 실행할까요?", "Run this command?"));
    const heading = node("small", words().commandToRun);
    const command = node("pre", details.command);
    command.dir = "ltr";
    summary.append(reason, heading, command, ...riskNotes(view));
    if (view.danger || view.masked) keys.append(typed);
    keys.append(allowing(button("approval-once", words().allow, () => press("1", true))),
      because.row(button("approval-deny", words().deny, () => press("n", false))));
    box.closest(".task-ask")?.screenRead?.();
    if (details.prefix) keys.append(allowing(button("approval-scope", words().reviewScope + " ›", reviewScope)));
    // On a small display sticky choices can sit over the tail. Make that overflow explicit.
    requestAnimationFrame(() => {
      if (!command.isConnected || command.getBoundingClientRect().bottom <= keys.getBoundingClientRect().top) return;
      heading.append(button("approval-end", tr("명령 끝 보기 ↓", "End of command ↓"), () => {
        const pane = box.closest("#reply-requests");
        if (pane) pane.scrollTop += command.getBoundingClientRect().bottom - keys.getBoundingClientRect().top + 8;
      }));
    });
  }
  async function load() {
    if (busy || !box.isConnected) return;
    busy = refresh.disabled = true;
    invalidate();
    status.textContent = words().loading;
    try {
      const response = await fetch(ask.screen, {headers:apiHeaders(true), cache:"no-store"});
      const result = await response.json();
      if (!response.ok || result.error) {
        status.textContent = words()[result.error] || words().saveFailed;
        return;
      }
      status.textContent = "";
      show(result);
      if (view.waitSince && view.screen?.trim() && box.getClientRects().length && document.hasFocus() && !document.hidden) {
        markReviewed(ask, view);
      }
    } catch {
      status.textContent = words().offline;
    } finally { busy = refresh.disabled = false; }
  }
  async function press(key, allow) {
    if (!usable()) return;
    const {hash, waitSince} = view, confirm = typed.value.trim().toLowerCase();
    busy = refresh.disabled = true;
    keys.replaceChildren();
    manual.hidden = true;
    status.textContent = words().saving;
    try {
      const {ok, result} = await postWrite(ask.keys, {hash, key, waitSince, ...(key === "n" ? because.given() : confirm ? {confirm} : {})}, crypto.randomUUID());
      if (ok && result.sent) {
        const sent = allow === undefined ? tr("키 전달됨", "Key sent") : allow ? tr("✓ 허용 전달됨", "✓ Allow sent") : tr("✕ 거부 전달됨", "✕ Deny sent");
        status.textContent = sent + tr(" · Codex의 처리 결과를 기다립니다.", " · waiting for Codex.");
        if (result.why === "missed") status.textContent = result.result;
        else because.clear();
        if (result.decision) answered?.(result);
      } else {
        invalidate();
        status.textContent = (words()[result.error] || result.result || words().saveFailed) + " " +
          tr("새로 읽은 후 다시 확인하세요.", "Read the prompt again.");
      }
    } catch {
      invalidate();
      status.textContent = tr("전달 여부 미확인 · 새로 읽어 확인하세요.", "Delivery unknown. Read the prompt again.");
    } finally {
      view = null;
      busy = refresh.disabled = false;
      if (box.isConnected) { stopPolling(); poll(); }
    }
  }
  return box;
}

function markReviewed(ask, view) {
  if (reviewedScreens.get(ask.screen) === view.waitSince) return;
  reviewedScreens.set(ask.screen, view.waitSince);
  if (reviewedScreens.size > 100) reviewedScreens.delete(reviewedScreens.keys().next().value);
  postWrite(ask.screen.replace(/\/screen$/, "/review"), {since:view.waitSince}, crypto.randomUUID()).catch(() => {
    if (reviewedScreens.get(ask.screen) === view.waitSince) reviewedScreens.delete(ask.screen);
  });
}

// answered: called when a key was a clear answer to the request of this panel.
const riskNotes = found => [found.danger && dangerOf(found, true), found.masked && dangerNote(words().askMasked(found.masked)),
  found.unknown && node("p", words().askUnknown)].filter(Boolean);
function screenPanel(ask, answered) {
  const box = node("div");
  box.className = "tab-screen";
  const open = node("button", words().showScreen);
  open.type = "button";
  const pre = node("pre");
  const keys = node("div");
  keys.className = "task-ask-actions";
  // With buttons of its own above, the request is read here and answered there. The keys stay for a terminal that these do not reach.
  const manual = ask.kind === "permission" && ask.token && node("details");
  if (manual) {
    manual.className = "screen-keys";
    manual.append(node("summary", language === "ko" ? "직접 키 선택" : "Choose a key manually"), keys);
    manual.hidden = true;
  }
  // The same step as the button Allow. The server asks for it too, by what the screen shows (top_risk).
  let risky = false;
  const note = node("div");
  // The way to say no. It is always one press, and it does not hide with the keys.
  const refusal = node("div");
  refusal.className = "task-ask-actions";
  const {typed, clear} = typedConsent(gate);
  const mayAllow = button => !["up", "down", "n"].includes(button.dataset.key);
  function gate(given) {
    if (risky) for (const button of keys.querySelectorAll("button")) button.disabled = !given && mayAllow(button);
  }
  const free = () => {
    controls().forEach(el => { el.disabled = false; });
    gate(["허용", "allow"].includes(typed.value.trim().toLowerCase()));
  };
  box.withdraw = clear;
  const status = node("span");
  status.setAttribute("role", "status");
  let hash = "", waitSince, quiet = 0;
  const checked = node("small");
  const controls = () => new Set([open, ...box.querySelectorAll("button, input")]);
  function show(view) {
    hash = view.hash;
    waitSince = view.waitSince ?? waitSince;
    checked.textContent = [view.terminal, new Date().toLocaleTimeString(language)].filter(Boolean).join(" · ");
    // The second click of a double click was meant for the prompt before this one.
    if (pre.textContent && pre.textContent !== view.screen) quiet = performance.now() + 500;
    pre.textContent = view.screen;
    keys.replaceChildren();
    refusal.replaceChildren();
    clear();
    risky = Boolean(view.danger || view.masked);
    if (manual) manual.hidden = true;
    note.replaceChildren(...(ask.danger || ask.masked || ask.unknown ? [] : riskNotes(view)));
    if (!ask.keys || !view.screen?.trim() || (ask.note === "codex" && !waitSince)) return;
    if (ask.kind === "question" && ask.token && !ask.note) return;
    const options = new Map();
    view.screen.split("\n").forEach(line => {
      const found = SCREEN_OPTION.exec(line);
      if (found) options.set(found[1], found[2]);
    });
    if (manual) manual.hidden = false;
    if (ask.kind === "permission") refusal.append(keyButton(words().deny, "n"));
    if (risky) keys.append(node("p", language === "ko" ? "번호와 Enter는 '허용'을 입력해야 눌립니다. 거부는 거부 단추로 합니다." :
      "The numbers and Enter need the word 'allow'. To refuse, press Deny."), typed);
    options.forEach((label, digit) => keys.append(keyButton(`${digit}. ${label}`, digit)));
    // 확인창 답에 필요한 키만 (서버도 y·n·숫자·방향키·Enter 만 받음, 자유 글 없음)
    // The letter y does nothing in a prompt of Claude. Codex has a panel of its own.
    [...ask.kind === "permission" ? [] : [["y", "y"], ["n", "n"]], ["↑", "up"], ["↓", "down"], ["Enter", "enter"]]
      .forEach(([label, value]) => keys.append(keyButton(label, value)));
  }
  function keyButton(label, value) {
    const button = node("button", label);
    button.type = "button";
    button.dataset.key = value;
    button.addEventListener("click", () => { if (performance.now() >= quiet) press(value); });
    return button;
  }
  async function load() {
    controls().forEach(el => { el.disabled = true; });
    status.textContent = "";
    try {
      const response = await fetch(ask.screen, {headers: apiHeaders(true), cache: "no-store"});
      const view = await response.json();
      if (!response.ok || view.error) {
        pre.textContent = checked.textContent = "";
        keys.replaceChildren();
        refusal.replaceChildren();
        status.textContent = words()[view.error] || words().saveFailed;
      }
      else {
        waitSince = view.waitSince;
        show(view);
        open.textContent = words().refreshScreen;
      }
    } catch {
      status.textContent = words().offline;
    }
    free();
  }
  async function press(key) {
    controls().forEach(el => { el.disabled = true; });
    status.textContent = words().saving;
    try {
      const {ok, result} = await postWrite(ask.keys, {hash, key, waitSince, ...(risky && typed.value ? {confirm: typed.value.trim().toLowerCase()} : {})}, crypto.randomUUID());
      if (!ok) status.textContent = words()[result.error] || words().saveFailed;
      else {
        status.textContent = result.sent ? result.result : words()[result.error] || result.result;
        if (result.error === "confirmDanger" && !risky) {  // one of several prompts: only the server saw which one is shown
          risky = true;
          keys.prepend(typed);
        }
        if (result.screen !== undefined) show(result);  // 화면이 바뀌었으면 새 화면을 보여 주고 다시 누르게
        else if (result.sent) {
          keys.replaceChildren();
          refusal.replaceChildren();
          hash = "";
          clear();
          setTimeout(() => { if (box.isConnected) load(); }, 700);
          if (result.decision) await answered?.(result);
        }   // 보낸 뒤 화면이 어떻게 바뀌었는지 다시 읽음
      }
    } catch {
      status.textContent = words().offline;
    }
    free();
  }
  open.addEventListener("click", load);
  box.opener = open;
  box.append(open, checked, pre, note, refusal, manual || keys, status);
  return box;
}

function taskMessageButton({to, replyTo, reason}) {
  const button = node("button", "✉ " + words().compose + (reason ? " · " + words()[reason] : ""));
  button.type = "button";
  button.className = "task-message";
  button.disabled = !to;
  if (to) button.addEventListener("click", () => openEditor("messages", {id: to}, false, replyTo));
  return button;
}

// Escape closes the editor, also by accident. The text of a memo or a message waits for the next time that it is opened (unsavedText).
const typedFields = () => [...ui["edit-fields"].querySelectorAll('[name="title"], [name="subject"], [name="body"]')];
const typedText = () => Object.fromEntries(typedFields().map(field => [field.name, field.value]));
// Whether the open editor has text that is kept nowhere yet.
const openText = () => Boolean(ui.editor.open && editContext?.textKey) &&
  JSON.stringify(typedText()) !== JSON.stringify(editContext.shown?.values || editContext.written);
// The window comes back as it was left, with the recipient and also without one. An entry may hold an older one that was not used yet.
function settle(context) {  // the text that came back was used, or is not wanted
  if (!context.shown || unsavedText.get(context.textKey) !== context.shown) return;
  if (context.shown.older) unsavedText.set(context.textKey, context.shown.older);
  else unsavedText.delete(context.textKey);
}
function keepTyping(context, id) {
  if (!["memos", "messages"].includes(context.view)) return;
  context.textKey = JSON.stringify([context.view, id ?? null, context.replyTo ?? null, context.data?.dispatch ?? null]);
  context.written = typedText();
  context.startTo = id ?? null;
  const kept = unsavedText.get(context.textKey);
  if (!kept) return;
  const fill = values => typedFields().forEach(field => {
    field.value = values[field.name] ?? field.value;
    field.dispatchEvent(new Event("input", {bubbles: true}));
  });
  const note = node("p"), said = node("span"), actions = node("span"), drop = node("button", inLanguage("버리기", "Discard"));
  const back = () => {
    context.shown = kept;
    context.startTo = kept.to ?? null;
    said.textContent = inLanguage("저장하지 않은 글을 되살렸습니다.", "Your unsaved text is back.");
    context.recipientGone = () => { said.textContent = inLanguage("저장하지 않은 글을 되살렸습니다. 받을 세션이 끝났거나 다른 세션으로 이어졌으니 다시 고르세요.", "Your unsaved text is back. The session it was for has ended or goes on as another one. Pick a session."); };
    fill(kept.values);
  };
  note.className = "unsaved-note";
  note.setAttribute("role", "status");
  drop.type = "button";
  drop.onclick = () => {
    if (context.shown) fill(context.written);
    context.shown = kept;
    settle(context);
    context.shown = null;
    context.startTo = id ?? null;
    context.recipientGone = null;
    context.restart?.();
    note.remove();
    typedFields().at(-1).focus();
  };
  actions.append(drop);
  note.append(said, actions);
  ui["edit-fields"].prepend(note);
  // Someone else changed the memo since. The old text must not go over the new one unseen.
  if (kept.version !== context.data?.version) {
    said.textContent = inLanguage("그사이 메모가 바뀌었습니다. 아래는 바뀐 글입니다.", "This memo has changed since. Below is the new text.");
    const use = node("button", inLanguage("쓰던 글로 바꾸기", "Replace with my text"));
    use.type = "button";
    use.onclick = () => {
      back();
      use.remove();
      typedFields().at(-1).focus();
    };
    actions.prepend(use);
  } else back();
  return typedFields().at(-1);
}

async function openEditor(view, row, editingState = false, replyTo = null) {
  if (!writable || ui.editor.open) return;
  const send = view === "messages";
  const data = editingState ? row.stateEdit : row?.edit;
  const context = {view, id: send ? null : row?.id, data, editingState, replyTo, requestId: crypto.randomUUID()};
  editContext = context;
  ui["edit-fields"].replaceChildren();
  ui["edit-error"].hidden = true;
  ui["edit-title"].textContent = editingState ? words().editTaskState : send ? words().compose
    : view === "settings" ? words().editJson : view === "tasks" ? words().editTags : !row ? words().newMemo : words().edit;
  ui["save-edit"].textContent = send ? words().send : words().save;
  ui["cancel-edit"].textContent = words().cancel;
  ui["save-edit"].disabled = send;
  let setRecipients;
  if (editingState) {
    const select = editField("state", words().taskState,
      editSelect(editableTaskStates.map(state => [state, words().stateLabels[state]])), data.state);
    const note = editField("waitingNote", words().waitingDetails, node("input"), data.waitingNote || "");
    note.maxLength = 80;
    note.placeholder = words().waitingNoteHint;
    const showNote = () => { note.parentElement.hidden = note.disabled = select.value !== "waiting-session"; };
    select.addEventListener("change", showNote);
    showNote();
  } else if (view === "tasks") {
    editTags(context);
  } else if (view === "memos") {
    const title = editField("title", words().subject, node("input"), data?.title);
    title.maxLength = 240;
    title.required = true;
    const body = editField("body", words().body, node("textarea"), data?.body);
    body.maxLength = 4000;
    if (data?.dispatch) {
      ui["edit-title"].textContent = language === "ko" ? "문답을 메모로 저장" : "Save Q&A to memo";
      const note = node("p", language === "ko" ? "저장한 내용은 일반 메모에 표시됩니다. 남길 내용만 골라 편집하세요." :
        "This excerpt will appear in ordinary memos. Keep only what you want to share.");
      ui["edit-fields"].prepend(note);
      const total = node("small");
      total.setAttribute("role", "status");
      const check = () => {
        const n = [...title.value.trim()].length + (body.value.trim() ? 2 + [...body.value.trim()].length : 0);
        total.textContent = n + " / 4000" + (n > 4000 ? (language === "ko" ? " · 저장할 부분만 남겨 주세요." : " · Shorten the excerpt to save.") : "");
        ui["save-edit"].disabled = n > 4000 || saving;
      };
      title.oninput = body.oninput = check;
      ui["edit-fields"].append(total);
      check();
    }
  } else if (view === "settings") {
    const editable = (states.settings.data?.rows || []).filter(item => item.edit?.value !== undefined);
    context.values = Object.fromEntries(editable.map(item => [item.edit.key, item.edit.value]));
    context.versions = Object.fromEntries(editable.map(item => [item.edit.key, item.edit.version]));
    ui["edit-fields"].append(node("p", words().jsonHint));
    const json = editField("json", "JSON", node("textarea"), JSON.stringify(context.values, null, 2));
    json.spellcheck = false;
    json.className = "json-input";
  } else if (send) {
    setRecipients = recipientPicker(context);
    editField("subject", words().subject, node("input")).maxLength = 160;
    const body = editField("body", words().body, node("textarea"));
    body.maxLength = 4000;
    body.required = true;
  }
  const typing = keepTyping(context, row?.id);
  ui.editor.showModal();
  typing?.focus();  // not on "Discard"
  if (send || view === "tasks") ui["edit-fields"].querySelector(send && row?.id ? "textarea" : editingState ? "select" : "input").focus();
  if (!send) return;
  try {
    const response = await fetch("/api/recipients", {headers: {"X-Stoner-Token": token}, cache: "no-store"});
    if (editContext !== context || !ui.editor.open) return;
    if (!response.ok) return editError(response.status === 401 ? "auth" : "unavailable");
    const {rows} = await response.json();
    if (editContext !== context || !ui.editor.open) return;
    context.restart = () => { if (context.startTo) setRecipients(rows, context.startTo); };
    setRecipients(rows, context.startTo);
    if (rows.length && context.startTo && !rows.some(item => item.id === context.startTo)) context.recipientGone?.();
    if (!rows.length) editError("noSessions");
  } catch {
    if (editContext === context && ui.editor.open) editError("offline");
  }
}

ui["new-item"].addEventListener("click", () => openEditor(active));
ui["edit-item"].addEventListener("click", () => {
  const row = chosen(states[active]);
  if (row) openEditor(active, row);
});
ui["edit-task-state"].addEventListener("click", () => {
  const row = chosen(states.tasks);
  if (active === "tasks" && row?.stateEdit) openEditor("tasks", row, true);
});
ui["task-quick-done"].addEventListener("click", async () => {
  const state = states.tasks;
  const row = chosen(state);
  if (active !== "tasks" || !row?.stateEdit || ui["task-quick-done"].hidden || quickTaskDone?.pending) return;
  const focused = document.activeElement === ui["task-quick-done"];
  const progress = quickTaskDone = {id: row.id, pending: true};
  renderDetail();
  if (focused) ui.close.focus({preventScroll: true});
  try {
    const {ok, result} = await postWrite(`/api/tasks/${encodeURIComponent(row.id)}/state`,
      {version: row.stateEdit.version, state: "done"}, crypto.randomUUID());
    if (!ok) {
      progress.error = result.error;
      return;
    }
    quickTaskDone = null;
    if (active === "tasks") {
      if (state.selected === row.id && state.status && state.status !== "done") state.status = "done";
      topNav.save();
      stopPolling();
      poll();
    }
  } catch {
    progress.error = "offline";
  } finally {
    progress.pending = false;
    if (active === "tasks" && quickTaskDone === progress) renderDetail();
  }
});
ui["cancel-edit"].addEventListener("click", () => {
  settle(editContext);
  ui.editor.close();
});
ui.editor.addEventListener("cancel", event => {
  if (saving) return event.preventDefault();
  const context = editContext;
  if (!context.textKey) return;
  const values = typedText(), to = context.recipient === undefined ? context.startTo : context.recipient;  // undefined: the list is still loading
  settle(context);
  if (JSON.stringify(values) === JSON.stringify(context.written)) return;
  unsavedText.set(context.textKey, {values, version: context.data?.version, to, older: unsavedText.get(context.textKey)});
});
ui["edit-form"].addEventListener("submit", async event => {
  event.preventDefault();
  if (!editContext || saving || ui["save-edit"].disabled) return;
  const {view, id, data, editingState} = editContext;
  const values = Object.fromEntries(new FormData(ui["edit-form"]));
  let payload = values;
  if (editingState) {
    payload = {version: data.version, state: values.state};
    if (values.waitingNote !== undefined && values.waitingNote !== (data.waitingNote || "")) {
      payload.waitingNote = values.waitingNote;
    }
    if (payload.state === data.state && !("waitingNote" in payload)) return ui.editor.close();
  } else if (view === "tasks") {
    const selected = [...editContext.tags].sort();
    if (JSON.stringify(selected) === JSON.stringify([...data.version].sort())) return ui.editor.close();
    payload = {version: data.version, tags: selected};
    if (editContext.newTags.size) {
      payload.newTags = [...editContext.newTags].map(([name, input]) => ({name, description: input.value.trim()}));
      if (payload.newTags.some(tag => !tag.description)) return editError("tagDefinition");
    }
  } else if (view === "memos" && data?.dispatch) {
    payload = {...data.dispatch, title: values.title, body: values.body};
  } else if (view === "memos" && id) {
    if (values.title === data.title && values.body === data.body) {
      settle(editContext);
      return ui.editor.close();
    }
    payload = {title: values.title, body: values.body, version: data.version};
  } else if (view === "settings") {
    let parsed;
    try {
      parsed = JSON.parse(values.json);
    } catch {
      return editError("invalidJson");
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)
        || Object.values(parsed).some(value => typeof value !== "string")) return editError("invalidJson");
    const changed = Object.keys(parsed).filter(key => parsed[key] !== editContext.values[key]);
    if (!changed.length) return ui.editor.close();
    payload = {
      values: Object.fromEntries(changed.map(key => [key, parsed[key]])),
      versions: Object.fromEntries(changed.map(key => [key, editContext.versions[key] ?? ""]))
    };
  } else if (view === "messages") {
    if (!editContext.recipient) return editError("invalid");
    payload = {to: editContext.recipient, subject: values.subject, body: values.body};
    if (editContext.replyTo) payload.replyTo = editContext.replyTo;
    const {asked} = editContext;  // whether these words are meant for the prompt
    if (asked && asked.body === payload.body && asked.to === payload.to) {
      if (Date.now() - asked.at < 1500) return;  // a double press is not a second thought
      payload.sure = true;
    }
  }
  saving = true;
  ui["save-edit"].disabled = true;
  ui["cancel-edit"].disabled = true;
  ui["edit-error"].hidden = true;
  try {
    const savingNote = view === "memos" && data?.dispatch;
    const path = savingNote ? "/api/dispatcher/memo" : `/api/${view}${id ? "/" + encodeURIComponent(id) : ""}${editingState ? "/state" : ""}`;
    const {ok, result} = await postWrite(path, payload, editContext.requestId);
    if (!ok) {
      if (result.error === "maybeDecision") Object.assign(editContext, {asked: {body: payload.body, to: payload.to, at: Date.now()}, requestId: crypto.randomUUID()});
      return editError(result.error, view === "settings" && result.detail
        ? `${words()[result.error] || words().saveFailed} · ${result.detail}` : result.detail);
    }
    settle(editContext);
    ui.editor.close();
    status(view === "messages" ? "sent" : "stored");
    if (savingNote) {
      dispatchHistory.saved(data.dispatch, result.id);
      stopPolling();
      poll();
    } else if (active === view) {
      states[active].selected = view === "messages" ? null : result.id;
      if (editingState && states.tasks.status && taskState(payload) !== states.tasks.status) states.tasks.status = "";
      topNav.save();
      stopPolling();
      poll();
    }
  } catch {
    editError("offline");
  } finally {
    saving = false;
    ui["save-edit"].disabled = false;
    ui["cancel-edit"].disabled = false;
  }
});

let weeklyJob;
let weeklyReports = [];
const openWeeks = new Set();
let weeklyTimer;
let weeklyRequest;
let startingWeekly = false;
let dismissedWeekly = false;

// 주간 리포트가 다루는 주: 그 날이 든 주 월요일 ~ 일요일 (digest.period 와 같은 로컬 날짜)
const isoDay = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

function weekOf(day) {
  const monday = new Date(day.getFullYear(), day.getMonth(), day.getDate() - (day.getDay() + 6) % 7);
  const sunday = new Date(monday.getFullYear(), monday.getMonth(), monday.getDate() + 6);
  return `${isoDay(monday)} ~ ${isoDay(sunday)}`;
}

// 고른 기간에 든 날 (YYYY-MM-DD). 이번 주는 null (서버 기본), 주 고르기에서 날짜가 없으면 ""
function weeklyDay() {
  if (ui["weekly-this"].checked) return null;
  if (ui["weekly-last"].checked) {
    const today = new Date();
    return isoDay(new Date(today.getFullYear(), today.getMonth(), today.getDate() - 7));
  }
  return ui["weekly-day"].value;
}

function renderWeekly() {
  const reportTab = active === "report";
  const generating = startingWeekly || weeklyJob?.state === "generating";
  const hasResult = weeklyJob?.state === "published";
  ui["pr-panel"].hidden = !personal || !reportTab;
  ui["pr-title"].textContent = language === "ko" ? "PR 리뷰 현황" : "PR review digest";
  ui["pr-repos"].setAttribute("aria-label", language === "ko" ? "GitHub 저장소" : "GitHub repositories");
  ui["pr-load"].textContent = language === "ko" ? "PR 조회" : "Load PRs";
  ui["weekly-controls"].hidden = !reportTab;
  ui["weekly-title"].textContent = words().weeklyTitle;
  ui["weekly-summary-label"].textContent = words().weeklySummary;
  ui["weekly-summary"].disabled = generating;
  ui["weekly-publish"].textContent = words().weeklyPublish;
  ui["weekly-publish"].disabled = generating;
  // 리포트 탭에선 영수증 카드처럼 카드 안에 진행·결과를 보이고, 다른 탭에서만 위쪽 알림 줄로 보임
  ui["weekly-progress"].hidden = reportTab || !generating && (!weeklyJob || dismissedWeekly);
  ui["weekly-spinner"].hidden = !generating;
  const status = generating ? words().weeklyGenerating : hasResult
    ? words()[weeklyJob.warning || "weeklyPublished"] : words()[weeklyJob?.error] || words().reportGenerateFailed;
  if (ui["weekly-status"].textContent !== status) ui["weekly-status"].textContent = status;
  ui["report-now-label"].hidden = ui["report-publish-label"].hidden = !reportTab;
  ui["report-now-label"].textContent = words().reportNow;
  ui["report-publish-label"].textContent = words().reportPublishGroup;
  ui["weekly-period-label"].textContent = words().receiptPeriod;
  ui["weekly-this-label"].textContent = words().weeklyThisWeek;
  ui["weekly-last-label"].textContent = words().weeklyLastWeek;
  ui["weekly-pick-label"].textContent = words().weeklyPick;
  ui["weekly-day"].hidden = !ui["weekly-pick"].checked;
  ui["weekly-day"].max = isoDay(new Date());
  ui["weekly-day"].setAttribute("aria-label", words().weeklyPick);
  for (const id of ["weekly-this", "weekly-last", "weekly-pick", "weekly-day"]) ui[id].disabled = generating;
  const chosen = weeklyDay();
  ui["weekly-period"].textContent = chosen === "" ? "" : weekOf(chosen ? new Date(`${chosen}T00:00:00`) : new Date());
  ui["weekly-controls"].dataset.state = generating ? "printing" : hasResult ? "issued" : "";
  const cardStatus = generating || weeklyJob ? status : "";
  ui["weekly-card-status"].hidden = !cardStatus;
  if (ui["weekly-card-status"].textContent !== cardStatus) ui["weekly-card-status"].textContent = cardStatus;
  ui["weekly-card-result"].hidden = !hasResult;
  if (hasResult) {
    ui["weekly-card-result"].href = `/reports/${weeklyJob.id}`;
    ui["weekly-card-result"].textContent = words().weeklyOpen;
  }
  ui["weekly-dismiss"].textContent = words().weeklyClose;
  ui["weekly-dismiss"].hidden = generating;
  ui["weekly-result"].hidden = !hasResult;
  if (hasResult) {
    ui["weekly-result"].href = `/reports/${weeklyJob.id}`;
    ui["weekly-result"].textContent = words().weeklyOpen;
  }
  ui["weekly-history"].hidden = !reportTab;
  ui["weekly-history-title"].textContent = words().weeklyHistory;
  ui["weekly-empty"].hidden = weeklyReports.length > 0;
  ui["weekly-empty"].textContent = words().weeklyEmpty;
  if (!reportTab) return;
  const date = new Intl.DateTimeFormat(language, {dateStyle: "medium"});
  const timestamp = new Intl.DateTimeFormat(language, {dateStyle: "medium", timeStyle: "short"});
  const publication = ({id, publishedAt}, label) => {
    const link = node("a", label);
    link.href = `/reports/${id}`;
    const published = new Date(publishedAt * 1000);
    const time = node("time", timestamp.format(published));
    time.dateTime = published.toISOString();
    return [link, time];
  };
  // 같은 주를 다시 발행하면 최신 것만 보이고, 이전 발행은 '상세보기' 안에 (history 는 주·발행 시각 내림차순)
  const weeks = new Map();
  for (const report of weeklyReports) weeks.set(report.week, [...weeks.get(report.week) || [], report]);
  const entries = [...weeks].map(([week, [latest, ...older]]) => {
    const start = new Date(`${week}T00:00:00`);
    const end = new Date(start);
    end.setDate(start.getDate() + 6);
    const row = node("li");
    row.append(...publication(latest, date.formatRange(start, end)));
    if (older.length) {
      const more = node("details");
      more.open = openWeeks.has(week);
      more.addEventListener("toggle", () => more.open ? openWeeks.add(week) : openWeeks.delete(week));
      const list = node("ul");
      list.append(...older.map(report => {
        const item = node("li");
        item.append(...publication(report, words().weeklyEarlier));
        return item;
      }));
      more.append(node("summary", `${words().weeklyDetails} · ${words().weeklyOlder.replace("{n}", older.length)}`), list);
      row.append(more);
    }
    return row;
  });
  const focused = ui["weekly-entries"].contains(document.activeElement) ? document.activeElement.href : null;
  ui["weekly-entries"].replaceChildren(...entries);
  if (focused) [...ui["weekly-entries"].querySelectorAll("a")].find(link => link.href === focused)?.focus({preventScroll: true});
}

function pollWeeklySoon() {
  clearTimeout(weeklyTimer);
  if (!document.hidden && (active === "report" || weeklyJob?.state === "generating")) {
    weeklyTimer = setTimeout(refreshWeekly, weeklyJob?.state === "generating" ? 1000 : 5000);
  }
}

async function refreshWeekly() {
  if (startingWeekly || weeklyRequest || !token || document.hidden) return;
  const request = new AbortController();
  weeklyRequest = request;
  try {
    const response = await fetch("/api/report/weekly", {
      headers: {"X-Stoner-Token": token}, cache: "no-store", signal: request.signal
    });
    if (!response.ok || request.signal.aborted) return;
    const {job, reports} = await response.json();
    if (request.signal.aborted) return;
    if (job?.id !== weeklyJob?.id || job?.state !== weeklyJob?.state) dismissedWeekly = false;
    weeklyJob = job;
    weeklyReports = reports;
    renderWeekly();
  } catch {
    // Keep the last known status; the scheduled refresh can reconnect.
  } finally {
    if (weeklyRequest === request) weeklyRequest = null;
    pollWeeklySoon();
  }
}

for (const id of ["weekly-this", "weekly-last", "weekly-pick", "weekly-day"]) {
  ui[id].addEventListener("change", () => renderWeekly());
}
ui["weekly-publish"].addEventListener("click", async () => {
  const payload = {summarize: ui["weekly-summary"].checked};
  const day = weeklyDay();
  if (day === "") {
    weeklyJob = {state: "failed", error: "weeklyPickInvalid"};
    renderWeekly();
    return;
  }
  if (day) payload.week = day;
  startingWeekly = true;
  dismissedWeekly = false;
  weeklyRequest?.abort();
  weeklyRequest = null;
  renderWeekly();
  const requestId = crypto.randomUUID();
  try {
    const {ok, result} = await postWrite("/api/report/weekly/publish", payload, requestId);
    weeklyJob = ok || result.error === "reportBusy" ? {state: "generating"} : {state: "failed", error: result.error};
  } catch {
    weeklyJob = {state: "failed", error: "offline"};
  } finally {
    startingWeekly = false;
    renderWeekly();
    refreshWeekly();
    pollWeeklySoon();
  }
});
ui["weekly-dismiss"].addEventListener("click", () => {
  dismissedWeekly = true;
  renderWeekly();
});

// 작업 영수증: 주간 리포트와 같은 방식 (백그라운드 발행 → 이력). 상태는 카드 안에 보임
let receiptJob;
let receiptReports = [];
const openReceipts = new Set();
let receiptTimer;
let receiptRequest;
let startingReceipt = false;
let receiptNotice = "";

function renderReceipt() {
  const reportTab = active === "report";
  const generating = startingReceipt || receiptJob?.state === "generating";
  const hasResult = receiptJob?.state === "published";
  const custom = ui["receipt-custom"].checked;
  ui["receipt-controls"].hidden = !reportTab;
  ui["receipt-controls"].dataset.state = generating ? "printing" : hasResult && !receiptNotice ? "issued" : "";
  ui["receipt-title"].textContent = words().receiptTitle;
  ui["receipt-period-label"].textContent = words().receiptPeriod;
  ui["receipt-recent-label"].textContent = words().receiptRecent;
  ui["receipt-custom-label"].textContent = words().receiptCustom;
  ui["receipt-dates"].hidden = !custom;
  ui["receipt-from"].setAttribute("aria-label", words().receiptFrom);
  ui["receipt-to"].setAttribute("aria-label", words().receiptTo);
  ui["receipt-summary-label"].textContent = words().receiptSummary;
  ui["receipt-short-label"].textContent = words().receiptShort;
  for (const id of ["receipt-recent", "receipt-custom", "receipt-from", "receipt-to", "receipt-summary", "receipt-short", "receipt-publish"]) {
    ui[id].disabled = generating;
  }
  ui["receipt-publish"].textContent = words().receiptPublish;
  const status = receiptNotice ? words()[receiptNotice] : generating ? words().receiptGenerating : hasResult
    ? words()[receiptJob.warning || "receiptPublished"]
    : receiptJob ? words()[receiptJob.error] || words().receiptFailed : "";
  ui["receipt-status"].hidden = !status;
  if (ui["receipt-status"].textContent !== status) ui["receipt-status"].textContent = status;
  ui["receipt-result"].hidden = !hasResult || Boolean(receiptNotice);
  if (hasResult) {
    ui["receipt-result"].href = `/reports/${receiptJob.id}`;
    ui["receipt-result"].textContent = words().receiptOpen;
  }
  ui["receipt-history"].hidden = !reportTab;
  ui["receipt-history-title"].textContent = words().receiptHistory;
  ui["receipt-empty"].hidden = receiptReports.length > 0;
  ui["receipt-empty"].textContent = words().receiptEmpty;
  if (!reportTab) return;
  const date = new Intl.DateTimeFormat(language, {dateStyle: "medium"});
  const timestamp = new Intl.DateTimeFormat(language, {dateStyle: "medium", timeStyle: "short"});
  const publication = ({id, publishedAt}, label) => {
    const link = node("a", label);
    link.href = `/reports/${id}`;
    const published = new Date(publishedAt * 1000);
    const time = node("time", timestamp.format(published));
    time.dateTime = published.toISOString();
    return [link, time];
  };
  // 같은 기간을 다시 발행하면 최신 것만 보이고, 이전 발행은 '상세보기' 안에 (history 는 마지막 날·발행 시각 내림차순)
  const periods = new Map();
  for (const report of receiptReports) {
    const key = `${report.start}/${report.end}`;
    periods.set(key, [...periods.get(key) || [], report]);
  }
  const entries = [...periods].map(([key, [latest, ...older]]) => {
    const row = node("li");
    row.append(...publication(latest, date.formatRange(new Date(`${latest.start}T00:00:00`), new Date(`${latest.end}T00:00:00`))));
    if (older.length) {
      const more = node("details");
      more.open = openReceipts.has(key);
      more.addEventListener("toggle", () => more.open ? openReceipts.add(key) : openReceipts.delete(key));
      const list = node("ul");
      list.append(...older.map(report => {
        const item = node("li");
        item.append(...publication(report, words().weeklyEarlier));
        return item;
      }));
      more.append(node("summary", `${words().weeklyDetails} · ${words().weeklyOlder.replace("{n}", older.length)}`), list);
      row.append(more);
    }
    return row;
  });
  const focused = ui["receipt-entries"].contains(document.activeElement) ? document.activeElement.href : null;
  ui["receipt-entries"].replaceChildren(...entries);
  if (focused) [...ui["receipt-entries"].querySelectorAll("a")].find(link => link.href === focused)?.focus({preventScroll: true});
}

function pollReceiptSoon() {
  clearTimeout(receiptTimer);
  if (!document.hidden && (active === "report" || receiptJob?.state === "generating")) {
    receiptTimer = setTimeout(refreshReceipt, receiptJob?.state === "generating" ? 1000 : 5000);
  }
}

async function refreshReceipt() {
  if (startingReceipt || receiptRequest || !token || document.hidden) return;
  const request = new AbortController();
  receiptRequest = request;
  try {
    const response = await fetch("/api/report/receipt", {
      headers: {"X-Stoner-Token": token}, cache: "no-store", signal: request.signal
    });
    if (!response.ok || request.signal.aborted) return;
    const {job, reports} = await response.json();
    if (request.signal.aborted) return;
    receiptJob = job;
    receiptReports = reports;
    renderReceipt();
  } catch {
    // Keep the last known status; the scheduled refresh can reconnect.
  } finally {
    if (receiptRequest === request) receiptRequest = null;
    pollReceiptSoon();
  }
}

for (const id of ["receipt-recent", "receipt-custom"]) {
  ui[id].addEventListener("change", () => {
    receiptNotice = "";
    renderReceipt();
  });
}
ui["receipt-publish"].addEventListener("click", async () => {
  const payload = {summarize: ui["receipt-summary"].checked, shortPrompts: ui["receipt-short"].checked};
  receiptNotice = "";
  if (ui["receipt-custom"].checked) {
    const [from, to] = [ui["receipt-from"].value, ui["receipt-to"].value];
    if (!from || !to) {
      receiptNotice = "receiptPeriodInvalid";
      renderReceipt();
      return;
    }
    Object.assign(payload, {from, to});
  }
  startingReceipt = true;
  receiptRequest?.abort();
  receiptRequest = null;
  renderReceipt();
  const requestId = crypto.randomUUID();
  try {
    const {ok, result} = await postWrite("/api/report/receipt/publish", payload, requestId);
    if (!ok && result.error === "receiptPeriod") receiptNotice = "receiptPeriodError";
    else receiptJob = ok || result.error === "reportBusy" ? {state: "generating"} : {state: "failed", error: result.error};
  } catch {
    receiptJob = {state: "failed", error: "offline"};
  } finally {
    startingReceipt = false;
    renderReceipt();
    refreshReceipt();
    pollReceiptSoon();
  }
});

function closeDetail() {
  const id = states[active].selected;
  if (board.backFrom(active, id)) return;
  chooseRow(null);
  focusRow(id);
  if (compact.matches || paneList()) document.activeElement.scrollIntoView({block:"nearest"});
}
function taskInfoLabel() {
  if (states.tasks.info) return language === "ko" ? "대화로 돌아가기" : "Back to chat";
  return language === "ko" ? "할 일 정보" : "Task info";
}
function setDetailInfo(value) {
  states[active].info = value;
  const b = element("session-info");
  b.setAttribute("aria-expanded", String(value));
  if (taskList()) b.textContent = taskInfoLabel();
  ui.detail.scrollTop = 0;
}
element("session-info").onclick = () => {
  setDetailInfo(!states[active].info);
  topNav.save();
};
const taskMenu = element("task-more");
const narrowTask = matchMedia("(max-width: 560px)");
function placeTaskSource() {
  const select = element("task-source");
  if (narrowTask.matches) taskMenu.querySelector("div").prepend(select);
  else taskMenu.before(select);
}
narrowTask.addEventListener("change", placeTaskSource);
placeTaskSource();
document.addEventListener("click", event => {
  if (!taskMenu.open || event.target.closest("#task-more summary, #task-source")) return;
  taskMenu.open = false;
  if (taskMenu.contains(event.target)) taskMenu.querySelector("summary").focus({preventScroll:true});
});
taskMenu.addEventListener("focusout", event => {
  if (event.relatedTarget && !taskMenu.contains(event.relatedTarget)) taskMenu.open = false;
});
ui.close.addEventListener("click", closeDetail);
document.addEventListener("keydown", event => {
  if (event.isComposing || event.keyCode === 229) return;
  if (event.key === "Escape" && taskMenu.open) {
    event.preventDefault();
    taskMenu.open = false;
    taskMenu.querySelector("summary").focus({preventScroll:true});
    return;
  }
  if (event.key === "Escape" && moreViews.open) {
    event.preventDefault();
    moreViews.open = false;
    moreLabel.focus({preventScroll:true});
    return;
  }
  if (element("desk-archive").open || element("approval-review").open) return;
  if (personal && !ui.editor.open && dispatcher.key(event)) return;
  if (event.target.matches?.(".conversation-row .row-title") && !event.metaKey && !event.ctrlKey && !event.altKey) {
    if (event.key === "m") {
      event.preventDefault();
      if (event.target.getAttribute("aria-expanded") === "true") conversation.focus();
      else event.target.click();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      const buttons = [...ui.rows.querySelectorAll(".row-title")];
      event.preventDefault();
      buttons[buttons.indexOf(event.target) + (event.key === "ArrowDown" ? 1 : -1)]?.focus();
    }
  }
  if (event.key === "Escape" && !ui.editor.open
      && !ui.detail.hidden && event.target !== ui.search) closeDetail();
});
// After the keys above: Escape first closes a menu of the pane. The address already names the row, so Back closes the pane by itself.
const listPane = sidePane(ui.detail, {shown: () => paneList() && !ui.detail.hidden ? states[active].selected : null,
  behind: () => [element("list"), element("task-states")], home: () => null, close: closeDetail,
  pick: el => {
    const title = el.closest("#rows .row-title"), id = title?.closest("[data-id]").dataset.id;
    if (!id || id === states[active].selected) return false;
    pressRow(id);
    return true;
  }});
// The head stays while the pane scrolls (dispatcher.css). Its height depends on the title, and what is scrolled to must end up below it.
const measureHead = () => ui.detail.style.setProperty("--head", ui.detail.querySelector("header").offsetHeight + "px");
new ResizeObserver(measureHead).observe(ui.detail.querySelector("header"));
matchMedia("(max-width: 1199px), (max-height: 600px)").addEventListener("change", () => {
  if (!paneList()) return;
  const held = element("list").contains(document.activeElement);  // the pane now covers the row that had the focus
  listPane.fit();
  if (held && listPane.covers()) ui.close.focus();
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    stopPolling();
    if (!leaving && (told || unsent())) tellServer();
    clearTimeout(weeklyTimer);
    clearTimeout(receiptTimer);
  } else {
    poll();
    refreshWeekly();
    refreshReceipt();
  }
});

// Only navigation goes into the address. Never replay a send, an answer or an approval.
// Free text never enters the URL or history.state. A copied URL cannot replay a search.
const topNav = (() => {
  const searches = new Map();
  const scopes = ["task", "owner", "topic"];
  const qaFilters = ["all", "waiting", "answered", "saved", "unread", "later"];
  let restoring = false, deferred = null;

  // A completed follow-up drops its quote without creating another Back step.
  function syncContext() {
    history.replaceState({...history.state, context:dispatcher.contextKey()}, "");
  }

  function save(edit = "") {
    if (restoring || pairing) return;
    const state = states[active];
    const params = new URLSearchParams({view:active});
    if (state.selected) params.set("id", state.selected);
    if (state.filter) params.set("filter", state.filter);
    if (state.audience) params.set("audience", state.audience);
    if (active === "tasks") {
      if (state.status) params.set("status", state.status);
      for (const section of taskSections) params.append("open", section);
    }
    if (["settings", "docs"].includes(active)) {
      params.set("sections", "1");
      for (const section of openSections) params.append("open", section);
    }
    if (state.info && state.selected) params.set("info", "1");
    if (state.selected && state.source && state.source !== "all") params.set("source", state.source);
    if (dispatcher.expanded()) params.set("desk", "1");
    const qa = dispatchHistory.route() || deferred;
    if (qa) {
      params.set("qa", qa.filter);
      if (qa.id) params.set("question", qa.id);
      if (qa.scope) params.set("scope", qa.scope);
      for (const key of scopes) if (qa.context?.[key]) params.set(key, qa.context[key]);
    }
    const previous = history.state;
    const replace = Boolean(edit && previous?.edit === edit);
    if (state.search || qa?.query) {
      const last = searches.get(previous?.find);
      const unchanged = last && last.list === state.search && last.qa === qa?.query;
      const key = (replace || unchanged) && previous?.find || crypto.randomUUID();
      if (!unchanged) {
        const terms = {list:state.search, qa:qa?.query};
        searches.set(key, terms);
        dispatchInbox.rememberSearch(key, terms);
      }
      params.set("find", key);
    }
    const url = location.pathname + "?" + params;
    const entry = {edit, find:params.get("find"), context:dispatcher.contextKey()};
    if (location.pathname + location.search === url && entry.context === previous?.context) return;
    if (replace || (fragment && !tokenSaved)) history.replaceState(entry, "", url + location.hash);
    else history.pushState(entry, "", url);
  }

  function ready() {
    if (!states.dispatcher?.data) return;
    const key = history.state?.find;
    if (key && !searches.has(key) && key === new URLSearchParams(location.search).get("find")) {
      const saved = dispatchInbox.search(key);
      if (saved) {
        searches.set(key, saved);
        states[active].search = ui.search.value = saved.list;
        if (states[active].data) renderRows(states[active]);
        if (deferred) deferred.query = saved.qa;
      }
    }
    if (!deferred) return;
    restoring = true;
    try {
      dispatchHistory.open(deferred);
      deferred = null;
    } finally {
      restoring = false;
    }
  }

  function restore() {
    restoring = true;
    const params = new URLSearchParams(location.search);
    const get = key => params.get(key)?.slice(0, 1024) || "";
    const find = history.state?.find === get("find") ? searches.get(get("find")) : null;
    // An address without a page keeps the layout it opened with, so that Back returns to it.
    active = views.includes(get("view")) ? get("view") : history.state?.home || (get("id") ? "tasks" : board.home());
    if (active !== get("view") && history.state?.home !== active) history.replaceState({...history.state, home:active}, "");
    const state = states[active];
    state.selected = get("id") || null;
    state.linked = state.linkedRef = null;
    state.status = active === "tasks" && primaryTaskStates.includes(get("status")) ? get("status") : "";
    state.audience = active === "messages" && ["agent", "user"].includes(get("audience")) ? get("audience") : "";
    state.filter = get("filter");
    state.search = ui.search.value = find?.list || "";
    state.info = get("info") === "1";
    state.source = ["top", "mail", "terminal"].includes(get("source")) ? get("source") : "all";
    focusConversation = null;
    if (active === "tasks") {
      taskSections.clear();
      for (const key of params.getAll("open")) if (["owner-ended", "done"].includes(key)) taskSections.add(key);
    }
    if (["settings", "docs"].includes(active) && get("sections")) {
      openSections.clear();
      for (const key of params.getAll("open")) openSections.add(key);
    }
    // Pasted task URLs lack the original tab's dispatcher context. Don't put
    // the general conversation or an unrelated draft under the task title.
    const showDesk = get("desk") === "1" && (!taskList() || !state.selected || Boolean(history.state?.context));
    dispatcher.resume(showDesk || get("view") === "dispatcher", history.state?.context);
    deferred = null;
    if (personal && qaFilters.includes(get("qa"))) {
      const context = {};
      for (const key of scopes) if (get(key)) context[key] = key === "task" ? Number(get(key)) : get(key);
      deferred = {id:get("question"), filter:get("qa"), query:find?.qa, scope:get("scope"),
        context:Object.keys(context).length ? context : null};
    } else if (element("desk-archive").open) element("desk-archive").close();
    restoring = false;
    ready();
  }
  window.addEventListener("popstate", () => {
    const view = active, was = states[active].selected;
    stopPolling();
    restore();
    render();
    if (paneList() && active === view && was && !states[active].selected &&
        (document.activeElement === document.body || ui.detail.contains(document.activeElement))) focusRow(was);
    if (active === "report") {
      refreshWeekly();
      refreshReceipt();
    }
    poll();
  });
  return {save, restore, ready, syncContext};
})();


topNav.restore();
render();
status("loading");
if (authFailed) status("auth", true);
else poll();

if (!authFailed) {
  refreshWeekly();
  refreshReceipt();
}

if (personal) {
  const input = ui["pr-repos"];
  const output = ui["pr-results"];
  const notice = ui["pr-status"];
  try { input.value = localStorage.getItem("stoner-pr-repos") || ""; } catch {}
  ui["pr-form"].addEventListener("submit", async event => {
    event.preventDefault();
    const ko = language === "ko";
    const repos = [...new Set(input.value.split(/[\s,]+/).filter(Boolean))];
    const request = crypto.randomUUID();
    input.disabled = ui["pr-load"].disabled = true;
    notice.textContent = ko ? "GitHub 조회 중…" : "Loading GitHub PRs…";
    output.replaceChildren();
    try {
      let poll = false;
      while (true) {
        const {ok, result} = await postWrite("/api/pr-digest", {repos, poll}, request);
        if (result.error === "invalid") {
          notice.textContent = ko ? "owner/repo 형식으로 1~10개 입력" : "Enter 1–10 owner/repo names";
          return;
        }
        if (!ok || result.error) throw new Error();
        if (result.pending) {
          poll = true;
          await new Promise(resolve => setTimeout(resolve, 1000));
          continue;
        }
        try { localStorage.setItem("stoner-pr-repos", repos.join(", ")); } catch {}
        const labels = ko ? ["🟢 바로 머지 가능", "🟡 내 PR · 리뷰 대기", "🟠 내 PR · 확인 필요",
          "🔵 내가 리뷰할 차례 · 처음 보는 것", "🔵 내가 리뷰할 차례 · 대화 중"]
          : ["🟢 Ready to merge", "🟡 Awaiting review", "🟠 Needs attention",
            "🔵 Requested reviews · New", "🔵 Requested reviews · In discussion"];
        const count = result.groups.flat().length;
        notice.textContent = (ko ? "총 " + count + "건" : count + " PRs") + " · " + new Date().toLocaleTimeString();
        result.groups.forEach((rows, index) => {
          if (!rows.length) return;
          output.append(node("h3", labels[index] + " (" + rows.length + ")"));
          for (const pr of rows) {
            const link = node("a", pr.repo + "#" + pr.number + " " + pr.title);
            link.href = "https://github.com/" + pr.repo + "/pull/" + pr.number;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            const updated = ko ? (pr.days ? pr.days + "일 전 갱신" : "오늘 갱신") : "updated " + pr.days + "d ago";
            const parts = [pr.author, updated, "+" + pr.added + "/-" + pr.removed];
            if (pr.last !== null) parts.push(ko ? "내 댓글 " + pr.last + "일 전" : "last response " + pr.last + "d ago");
            link.append(node("small", parts.filter(Boolean).join(" · ")));
            output.append(link);
          }
        });
        break;
      }
    } catch {
      notice.textContent = ko ? "조회 실패 · gh 인증과 저장소 접근 권한 확인 후 재시도" : "Could not load PRs. Check gh authentication and repo access, then retry.";
    } finally {
      input.disabled = ui["pr-load"].disabled = false;
    }
  });
}

// ---------- 다른 브라우저 연결 (운영자 모드) ----------
// 운영자 브라우저가 60초·1회용 연결 링크를 받고, 그 링크를 연 브라우저는 자기 전용 운영자 키를 받음.
// 키는 daemon 메모리에만 있어서 daemon 이 끝나면 모두 폐기됨. 연결된 브라우저는 이 창에서 하나씩 폐기.
const pairUi = Object.fromEntries(["pair-browser", "pair-dialog", "pair-title", "pair-help", "pair-link", "pair-copy",
  "pair-status", "pair-list-title", "pair-browsers", "pair-new", "pair-close"].map(id => [id, document.getElementById(id)]));
const pairText = (ko, en) => language === "ko" ? ko : en;
let pairTimer = null;

function storeOperator(key) {
  for (const storage of ["localStorage", "sessionStorage"]) {
    try {
      window[storage].setItem(tokenKey, token);
      if (key) window[storage].setItem(operatorKey, key);
      else window[storage].removeItem(operatorKey);
      return true;
    } catch {
      // Try the next store.
    }
  }
  return false;
}

async function operatorPost(path, payload = {}) {
  const response = await fetch(path, {
    method: "POST", cache: "no-store",
    headers: {"X-Stoner-Token": token, ...(personal ? {"X-Stoner-Operator": operator} : {}), "Content-Type": "application/json"},
    body: JSON.stringify(payload)
  });
  return {ok: response.ok, status: response.status, result: await response.json().catch(() => ({}))};
}

async function claimPairing() {
  history.replaceState(history.state, "", location.pathname + location.search);
  try {
    const {ok, result} = await operatorPost("/api/operator/claim", {code: pairCode});
    if (ok && result.operator && storeOperator(result.operator)) {
      location.reload();
      return;
    }
  } catch {
    // Report below.
  }
  // 상태 줄은 polling 이 덮어써서 따로 남김
  const notice = node("p", pairText("연결 링크가 만료됐거나 이미 쓰였습니다. 운영자 브라우저에서 새 링크를 만드세요",
    "This link expired or was already used. Create a new one in the operator browser"));
  notice.setAttribute("role", "alert");
  ui.updated.after(notice);
}

function pairCountdown(until) {
  clearInterval(pairTimer);
  const tick = () => {
    const left = Math.max(0, Math.round((until - Date.now()) / 1000));
    pairUi["pair-status"].textContent = left
      ? pairText(`${left}초 안에 다른 브라우저에서 한 번만 열 수 있습니다`, `Open it once in the other browser within ${left}s`)
      : pairText("만료됨 — 새 링크를 만드세요", "Expired — create a new link");
    if (!left) {
      clearInterval(pairTimer);
      pairUi["pair-link"].value = "";
      pairUi["pair-copy"].disabled = true;
    }
  };
  tick();
  pairTimer = setInterval(tick, 1000);
}

async function pairIssue() {
  pairUi["pair-new"].disabled = true;
  try {
    const {ok, result} = await operatorPost("/api/operator/pair");
    if (!ok) throw new Error(result.error);
    pairUi["pair-link"].value = `${location.origin}/#${token}.pair.${result.code}`;
    pairUi["pair-copy"].disabled = false;
    pairCountdown(Date.now() + result.expiresIn * 1000);
  } catch {
    pairUi["pair-status"].textContent = pairText("링크를 만들지 못했습니다", "Could not create a link");
  } finally {
    pairUi["pair-new"].disabled = false;
  }
}

async function pairList() {
  const list = pairUi["pair-browsers"];
  const {ok, result} = await operatorPost("/api/operator/browsers").catch(() => ({ok: false}));
  list.replaceChildren();
  if (!ok) return;
  for (const browser of result.browsers) {
    const item = node("li");
    const name = browser.label === "launch" ? pairText("처음 연 브라우저", "First browser") : browser.label || "?";
    const label = node("span", (browser.current ? pairText("이 브라우저 · ", "This browser · ") : "") + name);
    label.title = name;
    const revoke = node("button", pairText("폐기", "Revoke"));
    revoke.type = "button";
    revoke.addEventListener("click", async () => {
      const {ok: done, result: revoked} = await operatorPost("/api/operator/revoke", {id: browser.id});
      if (done && revoked.self) {
        storeOperator(null);
        location.reload();
        return;
      }
      pairList();
    });
    item.append(label, revoke);
    list.append(item);
  }
}

function pairOpen() {
  pairUi["pair-title"].textContent = pairText("다른 브라우저 연결", "Connect another browser");
  pairUi["pair-help"].textContent = pairText(
    "이 링크를 연 브라우저에서도 디스패처와 대화할 수 있습니다. 링크는 이 컴퓨터(127.0.0.1)에서만 열리고, 대시보드를 끄면 연결이 모두 끊깁니다.",
    "The browser that opens this link can also message the dispatcher. It only works on this computer (127.0.0.1), and every connection ends when the dashboard stops.");
  pairUi["pair-copy"].textContent = pairText("복사", "Copy");
  pairUi["pair-list-title"].textContent = pairText("연결된 브라우저", "Connected browsers");
  pairUi["pair-new"].textContent = pairText("새 링크", "New link");
  pairUi["pair-close"].textContent = pairText("닫기", "Close");
  pairUi["pair-dialog"].showModal();
  pairIssue();
  pairList();
}

if (personal) {
  pairUi["pair-browser"].hidden = false;
  pairUi["pair-browser"].textContent = pairText("다른 브라우저 연결", "Connect browser");
  pairUi["pair-browser"].addEventListener("click", pairOpen);
  pairUi["pair-new"].addEventListener("click", pairIssue);
  pairUi["pair-copy"].addEventListener("click", () => navigator.clipboard?.writeText(pairUi["pair-link"].value));
  pairUi["pair-close"].addEventListener("click", () => pairUi["pair-dialog"].close());
  pairUi["pair-dialog"].addEventListener("close", () => {
    clearInterval(pairTimer);
    pairUi["pair-link"].value = "";
  });
}
if (pairing && token) claimPairing();
