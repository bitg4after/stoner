# stoner tour

**English** · [한국어](tour.ko.md)

Every screen below uses fictional demo data (`scripts/demo_data.py`); no real company or personal data. For the commands behind each screen see [Usage](../README.md#usage); for what happens underneath see [architecture](architecture.md).

## 1. Status — what is in progress, and where

`stoner top` sessions tab: live sessions and the worktree each one works in
![top sessions](images/top-sessions.png)

In **Tasks**, `◆ #name` marks a goal lead. The **Sessions** tab groups each **◆ Goal lead** with its **↳ Workers** and shows progress and the due date. In the terminal, select the goal in the lead's session details and press Enter to inspect the key results. **Lead offline** means the assigned session is no longer active. **Unassigned** means no one holds the role.

![Goal leads, workers and key results in the terminal](images/top-goal-sessions.png)

On the web, select **Goals** next to **Tasks** and search for `#goal-name`. Use the **Goal lead** filter to see just the leads.

![Sessions grouped by goal on the web](images/web-ui/goal-sessions.png)

Work tab: Jira status, cleanup verdict and PRs per ticket; ◖ marks work with a live session
![top work](images/top-work.png)

Work detail: sessions and worktrees on that ticket, PRs, memos and events
![top work detail](images/top-work-detail.png)

Session detail: PRs the session opened, memos it left, messages sent and received
![top session detail](images/top-session-detail.png)

`stoner status`: the same picture as text for terminals and agents
![stoner status](images/cli-status.png)

## 2. Talk — messages and memos between sessions

Messages tab: handoffs, replies and delivery state
![top messages](images/top-messages.png)

Memos tab and writing a memo (`n`): first line is the title, multi-line with cursor movement
![top memos](images/top-memos.png)
![new memo](images/top-memo-new.png)

From outside: Telegram or Slack through `stoner listen` ([channels](channels.md)), and another person's stoner through [agentnet](agentnet.md).

## 3. Cleanup — removing finished worktrees

`stoner clean --ai` adds AI picks to the preview when a summarizer is configured. Without one, it shows the standard preview. `--apply` removes cleanup candidates.
![stoner clean --ai](images/cli-clean.png)

## 4. Review — what happened this week

`stoner report weekly`: summary, activity per day, in progress · done · to do
![report](images/report-work.png)

Expand a ticket row for what was done, done · in progress · to do, PRs, sessions and commits
![report expanded](images/report-expanded.png)

One day via the day strip / sessions view / to do (open memos · next steps · Jira backlog)
![report day](images/report-day.png)
![report sessions](images/report-sessions.png)

For a longer look back, `stoner report receipt --open` prints the last 30 days as a till receipt: prompts and sessions, days worked, an activity grid, hour and weekday bars, PRs and tickets, and (with `--summarize`) what you focused on, what pushed back and what you learned.
![report to do](images/report-todo.png)

A random color palette each time (Sage 40% of the time) — e.g. Tokyo Night, White · Coral
![report Tokyo Night](images/report-pal-tokyonight.png)
![report White Coral](images/report-pal-whitecoral.png)

## Settings

Language · TUI style · color palette · production branch per repo
![top settings](images/top-settings.png)
