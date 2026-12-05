-- stoner 사용자 메모 → macOS 미리알림 (reminders_osa.py 가 부름, docs/design/reminders-sync.md).
-- 값은 argv 로만 받음 — 메모 본문을 스크립트 문자열에 끼워 넣지 않음 (따옴표·개행으로 AppleScript 주입 불가).
-- argv: {"read", 목록 이름} → {"list": 목록 ID, "entries": [{rid, title, notes, done, modified}]}
--       {"peek", 목록 이름} → read 와 같지만 목록이 없으면 만들지 않고 빈 결과 (미리보기)
-- 목록은 미리알림 앱의 기본 계정(default account) 안에서만 찾고 만듦.
--       {"write", 목록 이름, ops JSON} → [{memo, rid, ok, error}] (op 하나가 실패해도 나머지는 계속)
-- 목록이 없으면 read 가 만듦. 같은 이름이 둘 이상이면 아무것도 안 하고 오류 9001.
-- 시각은 1970 기준 초 (현지 시각 날짜를 current date 와의 차이로 바꿈 → 날짜 표기·지역 설정에 안 흔들림).
use AppleScript version "2.4"
use framework "Foundation"
use scripting additions

on run argv
	set mode to item 1 of argv
	set listName to item 2 of argv
	set nowEpoch to (current application's NSDate's |date|()'s timeIntervalSince1970()) as real
	set nowDate to current date
	tell application "Reminders"
		-- 기본 계정 안에서만 찾고 만듦 (다른 계정의 같은 이름 목록을 고르지 않음)
		set theAccount to default account
		set found to (every list of theAccount whose name is listName)
		if (count of found) > 1 then error "stoner: duplicate list" number 9001
		if (count of found) = 0 then
			if mode is "peek" then return "{\"list\":\"\",\"entries\":[]}"
			if mode is not "read" then error "stoner: list missing" number 9002
			set theList to make new list at theAccount with properties {name:listName}
		else
			set theList to item 1 of found
		end if
		set listId to id of theList
	end tell
	if mode is "read" or mode is "peek" then return my readAll(theList, listId, nowEpoch, nowDate)
	if mode is "write" then return my writeOps(theList, item 3 of argv, nowEpoch, nowDate)
	error "stoner: unknown mode" number 9003
end run

on readAll(theList, listId, nowEpoch, nowDate)
	tell application "Reminders"
		set rids to id of every reminder of theList
		set names to name of every reminder of theList
		set bodies to body of every reminder of theList
		set dones to completed of every reminder of theList
		set mods to modification date of every reminder of theList
	end tell
	set entries to current application's NSMutableArray's array()
	repeat with i from 1 to count of rids
		set b to item i of bodies
		if b is missing value then set b to ""
		set n to item i of names
		if n is missing value then set n to ""
		set m to item i of mods
		if m is missing value then
			set mEpoch to 0
		else
			set mEpoch to nowEpoch + (m - nowDate)
		end if
		(entries's addObject:{|rid|:(item i of rids), |title|:n, |notes|:b, |done|:(item i of dones), |modified|:mEpoch})
	end repeat
	return my toJson({|list|:listId, |entries|:entries})
end readAll

on writeOps(theList, payload, nowEpoch, nowDate)
	set theString to current application's NSString's stringWithString:payload
	set theData to theString's dataUsingEncoding:(current application's NSUTF8StringEncoding)
	set {parsed, theErr} to current application's NSJSONSerialization's JSONObjectWithData:theData options:0 |error|:(reference)
	if parsed is missing value then error "stoner: bad input" number 9004
	set results to current application's NSMutableArray's array()
	repeat with op in (parsed as list)
		set opKind to |op| of op
		set rid to |rid| of op
		set ok to true
		set msg to ""
		try
			tell application "Reminders"
				if opKind is "create" then
					tell theList to set r to make new reminder with properties {name:(|title| of op), body:(|notes| of op)}
					set rid to id of r
				else
					set r to (first reminder of theList whose id is rid)
				end if
				if opKind is "delete" then
					delete r
				else
					if opKind is "update" then
						set name of r to (|title| of op)
						set body of r to (|notes| of op)
					end if
					set dueEpoch to |due| of op
					if dueEpoch ≥ 0 then
						set due date of r to nowDate + (dueEpoch - nowEpoch)
					else if opKind is "update" then
						try
							set due date of r to missing value
						end try
					end if
					set completed of r to (|done| of op)
				end if
			end tell
		on error errMsg number errNum
			set ok to false
			set msg to (errNum as text)
		end try
		(results's addObject:{|memo|:(|memo| of op), |rid|:rid, |ok|:ok, |error|:msg})
	end repeat
	return my toJson(results)
end writeOps

on toJson(obj)
	set {theData, theErr} to current application's NSJSONSerialization's dataWithJSONObject:obj options:0 |error|:(reference)
	if theData is missing value then error "stoner: json" number 9005
	return (current application's NSString's alloc()'s initWithData:theData encoding:(current application's NSUTF8StringEncoding)) as text
end toJson
