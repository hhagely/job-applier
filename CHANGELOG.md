# Changelog

<!--
Each version's section is that release's text on GitHub, and its bullet points are
what the app's update popover lists under "What's new". Write for the person using
the app, not for someone reading the code:

- Include: new features, bugs they could have hit that are now fixed, and changes
  to how something they use behaves. Say what they'll notice, in plain words.
- Leave out: refactors, tests, CI and release tooling, docs, dependency bumps,
  and internal fixes nobody could have seen.
- Group under "### New", "### Changed" and "### Fixed" as needed. Keep each bullet
  to one line, and keep the list short; the popover is small.

`make release` adds a section for the new version, with a TODO and the merged PR
titles hidden in a comment as raw material. `make release-tag` refuses to tag until
the TODO is replaced. The newest version goes first.
-->

## v0.10.0

- TODO: replace with the user-facing notes for this release.

<!-- Merged since the last release (raw material, not the notes):
  - Write user-facing release notes and check for updates hourly
  - Draft answers to written application questions
-->

## v0.9.0

### New
- Fill several Greenhouse applications at once: select drafted jobs on the Queue and click **Fill N applications**. Each apply page opens with the routine fields filled in from your Application details, plus your tailored resume and cover letter. You review each one and click Submit yourself.
- **Mark applied** records a filled application in one click.

### Changed
- Downloaded resumes and cover letters are named after you (`First-Last-Resume.pdf`) instead of the job id.

## v0.8.0

### New
- Application details: a new tab on Search keeps the answers application forms keep asking for (contact info, links, work authorization, and your own recurring questions), and can fill blanks from your resume.
- Search is split into Criteria, Companies, and Application details tabs.
- Suggest roles runs in the background, so you can leave the page while it works.

### Fixed
- Opening the app a second time brings the open window forward instead of starting another copy.
- If the app fails to start, the error now shows what went wrong and where its log file is.
- Follow-up dates no longer move back a day each time they're saved, for anyone east of UTC.
- Jobs you triage while a scoring run is going are no longer archived by that run.
- One job failing no longer stops the rest of a scoring run.
