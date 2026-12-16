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

## v0.11.0

### New
- **Fill N applications** now fills Ashby applications too: your details, location, resume and cover letter, plus yes/no and multiple-choice questions you've saved an answer for.
- Written questions on Ashby applications show up for drafting and **Insert into form**, as they do for Greenhouse.

### Fixed
- Greenhouse jobs at companies with their own careers site (Stripe, SpaceX, Pinterest and others) now fill in, instead of saying the page couldn't be filled.

## v0.10.0

### New
- Draft answers to an application's written questions ("Why do you want to work here?"): the job page and the Applications window list them, and **Draft with AI** writes an answer from your resume that you can edit. Anything your resume can't back up is flagged for you to add.
- Saved answers are filled into the form when the application opens, and **Insert into form** puts an edited answer into the open page.
- **Save for later forms** adds an answer to your saved answers in Application details, so the same question is filled on other applications.

### Changed
- The app checks for updates every hour while it's open, not only at launch, and no longer shows an error when it's offline.
- "What's new" in the update popup lists the changes you'll notice, instead of internal change titles.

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
