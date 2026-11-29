---
name: write-docs
description: "Use when writing or editing a file of documentation that will be committed (README, a docs/ page, release note, CHANGELOG, SKILL.md or agent instructions), or when writing up an analysis, findings, plan or hand-off notes. Keeps committed docs compact and timeless: no dates outside release headings and changelogs, no session history, no other projects' names. Working reports stay in an ignored folder. Not for commit messages or PR bodies."
---

# Writing docs

Committed docs are read many times by people who need to act now. Every sentence they skip
past costs every reader. Write the shortest page that still lets them act.

The repository's own conventions win. If its CLAUDE.md or existing docs keep dated
records (ADRs, decision logs, a dated `docs/` journal), follow them for those pages.

## First decide: committed doc or working note?

| | Committed doc | Working note |
| --- | --- | --- |
| Examples | README, `docs/`, release note, CHANGELOG, SKILL.md, code comments | analysis, investigation report, plan, resume or hand-off notes |
| Lives in | the repository | a folder that `git check-ignore` confirms is ignored |
| Dates, names, detail | **removed**, except below | allowed |

A working note never gets committed. If one has something worth keeping, rewrite that
part as a committed doc. Don't move the note into `docs/`.

Before saving a working note, run `git check-ignore -v <path>`. If the path isn't ignored,
pick a folder that is, or add one (`drafts/`, say) to `.git/info/exclude`. Don't edit the
shared `.gitignore` to hide your own notes.

## What a committed doc leaves out

- **Dates and session history:** no "on 2026-11-28 we found", "after yesterday's run", or
  "fixed in this session". Describe how things work now. How they got there belongs in
  git history and the PR.
- **Other projects, people and environments:** no client, game or teammate names, and no
  local paths or machine details. Write "a repository with no remote", not the project
  that happened to have none.
- **Process narrative:** no "first we tried X, then Y". Keep a rejected approach only if a
  reader would otherwise try it again, and then in one line with the reason.

**Exception:** release headings and CHANGELOG entries carry their version and date
(`## 1.4.0 - 2026-11-29`). Version numbers are fine anywhere.

## Keep it compact

- **One fact, one place.** Link to the page that owns a fact. Don't copy it.
- **Lead with what the reader does,** then the rules, then the edge cases. Skip
  overviews and introductions that only restate the title.
- **Tables and lists for rules,** prose only for the why.
- **Don't restate the code:** no argument lists that `--help` already prints, and no
  comments that say what the next line does.
- **Size limits:** a release note fits on one screen. A CHANGELOG entry gets one line per
  change. Instructions an agent reads on every run (SKILL.md, agent files, CLAUDE.md) get
  every line cut that doesn't change what the agent does.

## Before you finish

Read the page once just to delete. For each sentence, ask: would a reader act differently
without it? If not, cut it. Then search the diff for dates (`20[0-9][0-9]-`, month names) and
relative time ("yesterday", "last week", "this session"), and for any project or person
you worked with. Each date you find must sit in a release heading or a CHANGELOG entry,
or go.

Commit messages and PR bodies follow `commit-and-pr`. A PR may explain the incident
behind a change, because it is history.
