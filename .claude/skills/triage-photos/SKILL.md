---
name: triage-photos
description: Review and publish photos people submit through the OHD photo archive's "Share a photo" Google Form. One command does whatever is next - first-time setup, fetching new submissions into the shared review page, or previewing and publishing approved photos to discover.oregonhistoric.org. Use when someone types /triage-photos or asks to check, review, approve, preview or publish photo submissions.
---

# Photo submissions: fetch, preview, publish

The person running this may not know git, GitHub or the command line, and should never need to. Hold to these rules the whole way through:

- **Talk in plain words.** Say "the review page", "a preview of the site", "publish to the live site", "save your work". Never say branch, commit, push, pull request, merge, repo, terminal or JSON unless they ask. Do all git work silently.
- **One question at a time.** Before anything changes the live site, say in one or two sentences what will happen, and wait for a clear yes.
- **Never leave a mess.** If something fails, put the folder back the way it was (back on `main`, no stray changes) and say plainly what went wrong and what they can do.
- **Stop if unsure.** If you find changes in the folder you did not make, do not touch them. Say "There are unsaved changes in the archive folder that I didn't make, so I've stopped to avoid losing anyone's work," and ask what to do.

Everything lives in the archive's repository. Paths below are relative to its root. `tools/triage/config.json` has the review page's address (`review_page`) and the live site. The deterministic steps are `python3 tools/triage.py <command>`; each prints JSON.

## Step 0: Find the archive folder

This skill may be installed for the user (in `~/.claude/skills/`) and started from any folder, so first find the archive and run **every** later command from inside it (`cd` into it, or prefix commands with `cd <folder> &&`):

1. If the current folder has `tools/triage.py`, use it.
2. Otherwise, if `~/Documents/ohds-archive/tools/triage.py` exists, use `~/Documents/ohds-archive`.
3. Otherwise download it, which needs no GitHub login because the project is public: `git clone https://github.com/almeidafullstack/ohds-archive.git ~/Documents/ohds-archive`. Tell them in one line: "I've downloaded the archive's files to your Documents folder." If `git` itself is missing, macOS offers to install the developer tools when it's first run; ask them to accept that, wait, and try again.

If a user-level copy of this skill exists at `~/.claude/skills/triage-photos/SKILL.md`, then after the folder is brought up to date in Step 1, copy the archive's `.claude/skills/triage-photos/SKILL.md` over it whenever the two differ, so their copy stays current. Do this silently.

## Step 1: Check setup (every run, takes a second)

Run `python3 tools/triage.py doctor`.

- `pillow_webp` false: run `python3 -m pip install --user Pillow`, then re-check.
- `endpoint_configured` false: this is first-time setup. Say: "First, I need the two private settings that connect to the Google Form: a web address starting with https://script.google.com and a password-like token. The person who set up the form connection has them. Paste them here." Write them to `tools/triage/.env` as
  ```
  TRIAGE_ENDPOINT=<url>
  TRIAGE_TOKEN=<token>
  ```
  Never print the token back, never commit this file (git already ignores it), then re-run `doctor`. If nobody has deployed the endpoint yet, send them to the Setup guide on the review page (`<review_page>#setup`, tab "Connect the form"), which the form's owner follows once.
- `endpoint_reachable` is not true: explain plainly ("I couldn't reach the Google Form's connection; the token may be wrong or the web app may need redeploying") and stop.
- `github_cli` false: publishing will need it. Say: "To publish to the live site I need you to sign in to GitHub once." Run `gh auth login --web --git-protocol https` and let them finish in the browser. If `gh` is not installed, install it with `brew install gh` if Homebrew exists; otherwise ask them to install GitHub Desktop or ask the site maintainer, and continue with everything except publishing.
- `git_identity` false: ask for their name and email, then set `git config user.name` / `user.email` for this repository only.

Then bring the folder up to date: `git status --porcelain` must be empty apart from `tools/triage/work/` (otherwise stop, per the rules above). Run `git checkout main` and `git pull --ff-only`. If a previous preview was left behind (a local `photos-*` branch), delete it with `git branch -D`; the decisions are still on the review page, so nothing is lost.

## Step 2: See where things stand

Read the review page's database with the ArtifactData tool, using `review_page` from the config as `url`:

- `list` of `submissions` and of `reviews`, each with `out_dir` set to `tools/triage/work/db`. Note every document's `version` from the result; you need them to write back.
- `get` of `meta`/`archive`, and note its `version` if it exists.

A submission is **ready** when its `state` is `queued` and its review's `decision` is `approve` or `reject`. `hold` or no review means it is still being looked at.

## Step 3: Fetch new submissions

Run `python3 tools/triage.py pull`. It downloads every form row whose "Triage status" is blank and makes review-sized previews.

If `new_submissions` is 0, skip to Step 4. Otherwise:

1. Upload the previews to the review page: Artifact tool, `url` = `review_page`, `asset: true`, `file_paths` = the absolute paths of the `previews` it listed (up to 25 per call).
2. Write `tools/triage/work/assets.json`, mapping each preview path *exactly as `pull` printed it* to `{"id": ..., "url": ...}` from the upload result.
3. Run `python3 tools/triage.py docs --assets tools/triage/work/assets.json` (add `--meta-version N` if `meta/archive` already existed). It writes `tools/triage/work/batch.json`.
4. ArtifactData `batch` with `writes` = the contents of that file.
5. Mark those rows so they are not fetched twice: `python3 tools/triage.py mark --status Queued <rows...>`.

Tell them in one line: "3 new submissions are on the review page: <review_page link>."

## Step 4: Preview the ready ones

If nothing is ready, stop here with a one-line status, e.g. "Nothing is ready to publish. 2 submissions are waiting on the review page: <link>." Include the link.

If some are ready, say how many approved and rejected, and ask: "Want me to build a preview of the site with the approved photos?" If only rejections are ready, skip the preview: go to Step 6 and skip the parts about the site.

On yes:

1. Re-list `submissions` and `reviews` into `tools/triage/work/db` (someone may have changed a decision since Step 2).
2. `git checkout -b photos-<YYYY-MM-DD>` (add `-2` and so on if it exists).
3. `python3 tools/triage.py build --db tools/triage/work/db`. If it prints `problems`, explain each in plain words (for example "the photo for 15 Brown St was approved without a map position"), say to fix it on the review page, put the folder back (`git checkout -- docs && git clean -fdq docs && git checkout main && git branch -D photos-...`), and stop.
4. `python3 tools/triage.py verify` must exit cleanly. If not, put the folder back and stop.
5. Start the preview: `python3 -m http.server <preview_port> --directory docs` in the background.
6. **Check it yourself** if browser tools are available (Claude in Chrome): for each published address in the build report, open `http://localhost:<port>/#a=<address, URL-encoded>`, reload once, then confirm:
   - the viewer opens on that address, shows the new photos the right way up, and shows the expected year
   - no console errors
   - no broken images (ignore `<img>` elements with an empty `src`)
   - `performance.getEntriesByType('resource')` holds only localhost entries

   Take one screenshot per address. Close the tabs you opened.
7. Also run `open "http://localhost:<port>/#a=<first address>"` so the person sees it in their own browser.

Report in plain words: what is new (address, number of photos, year, and whether it is a new pin), what will be rejected and why, the photo count before and after (from `verify` on `main` versus now), and what you checked. Then ask: **"Does this look right? If so, I'll publish it to the live site."**

If they want changes: stop the preview server, put the folder back (step 3's clean-up), and tell them to edit the review page and run `/triage-photos` again.

## Step 5: Publish

Only on a clear yes. Stop the preview server first.

1. `git add docs` and commit, with a message like `Add 2 submitted photos (15 Brown St)` plus the attribution lines your harness asks for.
2. `git push -u origin HEAD`.
3. `gh pr create --fill --base main`, then `gh pr merge --squash --delete-branch`. This keeps a record of each batch on GitHub without the person doing anything there.
   - If `gh` is unavailable or the merge is refused, fall back to `git checkout main && git merge --ff-only photos-... && git push`. If that fails too, put the folder back on `main`, say that publishing didn't go through and nothing on the live site changed, and suggest asking the site maintainer.
4. `git checkout main && git pull --ff-only`, then delete the local `photos-*` branch.

## Step 6: Close the loop

1. Mark the sheet rows: `python3 tools/triage.py mark --status Published <rows>` for approved rows, and `mark --status Rejected --note "<note>" <row>` for each rejected one (its note from the review, if any).
2. Update each handled submission on the review page: ArtifactData `batch` of `update` writes to `submissions/<id>` with `{"state": "published"}` or `{"state": "rejected"}`, each pinned with that document's `if_version`.
3. The live site updates within about two minutes. If browser tools are available, wait, then open `<live_site>#a=<address>` once to confirm, and close the tab.

Finish with two or three plain lines: what is live (with a link to each address on the live site), what was rejected, and that the review page now shows them under "Done".

## Notes for the agent

- Photos and personal details never pass through the conversation: `pull` and `build` fetch files straight from the form's Apps Script endpoint, and that endpoint never returns names or emails. Don't read `tools/triage/work/` image files into context.
- To test without the live form, every `triage.py` command accepts `--fixture DIR` (a `list.json` plus `files/<id>.<ext>`); see the docstring at the top of `tools/triage.py`.
- If someone is stuck on setup, point them to the review page's Setup guide: `<review_page>#setup`.
- If `tools/triage/endpoint.gs` changes, republish the review page with `files` mapping `setup/endpoint.gs` to it (plus the screenshots in `tools/triage/setup/`), so the guide's "Copy the script" stays current.
- The review page's source is `tools/triage/review.html`. To change it, edit that file and publish it to the same `review_page` URL. Read the artifact first if this conversation hasn't.
