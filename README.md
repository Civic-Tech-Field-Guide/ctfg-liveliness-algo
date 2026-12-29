# ctfg-liveliness-algo

Works out whether a project listed on the [Civic Tech Field Guide](https://civictech.guide) is still alive, by checking the signals its listing points at and writing a score back to Airtable.

## How it runs

`.github/workflows/timeliness_check.yml` runs `timeliness_check.py` once a day on a `0 9 * * *` cron, and can be triggered by hand from the Actions tab. GitHub delays scheduled runs, so the real start time drifts a few hours past 09:00 UTC.

Each run handles `BATCH_SIZE` (200) records and works through the whole table over time. At that size a daily run clears the 8,700 eligible records that have never been checked in about six weeks. The queue is ordered by never-checked records first, oldest-created first within that pool, then by oldest `Last timeliness check`. Every record is written to Airtable as soon as it finishes, so a run that stalls or gets killed keeps its progress. A record that takes longer than `RECORD_TIME_BUDGET_S` (120s) is abandoned and stamped as checked so it cannot block the queue.

Secrets used: `AIRTABLE_PAT` and `LINKS_API_TOKEN` (required), `GITHUB_TOKEN` and `YOUTUBE_API_KEY` (optional, both raise the ceiling on what can be checked).

If GitHub refuses a call because the rate limit is spent, the run stops instead of scoring. A refusal is not an absence: scoring through one would write "no code activity" for a project that has plenty, and would exit green having done it. The record being checked and the rest of the batch are left unstamped, so they stay at the head of the queue for the next run. A repo now costs 4 to 6 calls, so a batch of 200 can need 1,200. With `GITHUB_TOKEN` set the ceiling is 5000 an hour; without it, 60, which one batch can exhaust on its own.

## Signals

| Source | What is checked |
| --- | --- |
| Website | Responds at all. 403 and 429 count as indeterminate, not dead, because they are usually bot blocking. A hard connection error is retried once before the site is called dead. An article URL is followed to find the project homepage. If the Website URL already points at an archive snapshot, the original URL is extracted and tried first, and the listing counts as live if the original answers. Liveness is judged by where a fetch lands, not by the status code alone: a domain whose owner has pointed it at a snapshot of itself answers 200 from an archive host, and does not count as live. A hostname the check's own DNS cannot find is looked up again through public resolvers (Cloudflare and Google, over HTTPS) before the site is called gone; if they find it, the site is left unjudged rather than scored as vanished. |
| GitHub | Last push, latest release, last commit, maintainer activity on issues and PRs, how much of the recent issue traffic got resolved, and whether the repo is archived. A profile URL is resolved to that account's most recently pushed repo. |
| Blog | Latest entry in an RSS or Atom feed, either from the Airtable field or discovered on the homepage. A stored feed that yields no date is often the blog's own page rather than its feed, so the feed that page advertises is looked for too. |
| News pages | The scorer follows the homepage's links to the site's own blog, news, updates and events pages, up to two of them. It scores the newest dated item it finds there the same way it scores a blog post. The link words cover the directory's main languages, for example noticias, actualités, berita, habari and お知らせ. Links to files are skipped, and an unlabelled date of today or yesterday is ignored, since news templates print the current date in their header. |
| Social | Last post date for YouTube, Bluesky, Medium, Reddit, Substack and Mastodon. Twitter/X, LinkedIn, Facebook and Instagram are checked for reachability only, since neither exposes a post date. Links come from the site's Links API (`/api/v1/links`, up to 8 per listing) and from scraping the homepage. |
| The page itself | What the site says about its own age: schema.org `dateModified` and `datePublished`, the usual meta tags, `time` elements, and visible lines such as "Last updated: 20 March 2026". A footer copyright naming this year or last is read separately as weak evidence that the site is being kept up. A page that says the thing has closed is read as an ending rather than a date. |

Maintainer activity on issues counts merged PRs, anything opened by an owner, member or collaborator, and an outsider's issue closed by somebody other than its author. An outsider merely filing an issue does not count, because a dead repo keeps collecting those.

The resolution rate answers a different question from that date: not when the tracker was last touched, but whether what came in is being dealt with. Of the 20 most recently updated issues and PRs, it counts the ones updated in the last 180 days and how many of those were closed or merged inside the same window. It is read from the request the issue dates already need, so it costs no extra API calls. Below 5 items in the window there is too little traffic to read and nothing is applied, which keeps a live two-person project with three issues a year from being marked unattended for having nothing to close.

The window matters. An all-time ratio of closed to open issues never decays, so a repo that closed 900 issues between 2015 and 2020 and nothing since still reads as well maintained, which is the opposite of what this tool is for.

Until September 2026 the site was fetched only to see whether it answered, and the page itself was thrown away. A project whose homepage plainly stated when it was last updated produced no date at all, and scored as though nothing had been found. Across thirty sampled listings, 52% of reachable sites state a date that can now be read.

The server's `Last-Modified` header is believed only when it is at least two days old. A page built fresh for each request answers with the time of the request, so one listing reached the top of the scale on a header that echoed the current second. A real file timestamp is days or months old; a server clock never is.

About one reachable site in ten serves a shell to a plain fetch and paints its text afterwards in the browser. Those are re-read through a headless browser, and only those. One listing's page carried twenty-seven characters of static text, and the notice that it had stopped taking reports existed only once its script had run. Where a page cannot be read even after that, the listing is recorded as unread rather than as a page that said nothing, and its footer copyright does not count: a shell's footer is not the project's.

Any date more than a day in the future is discarded. Commit dates, RSS pubDates and social post dates are all set by whoever published them, so a wrong clock or a deliberate stamp can otherwise make a stale project score full marks forever.

## Scoring

A GitHub or blog date sets a base score by age: 85 within 90 days, 80 within 180, 70 within a year, 55 within eighteen months, 35 within three years, 15 within five, 5 beyond that. That boundary sat at two years until September 2026, which meant a project whose last blog post was in October 2024 still read as Likely Active most of the way through 2026. A date the page states about itself uses the same shape capped at 70: under the 85 a commit earns, because a content system stamps `dateModified` when a template changes and a hand-written "last updated" line goes stale in place, and over the 55 a social post earns, because it is the project talking about itself on its own site. Social dates use the same brackets capped at 55 and drop to 0 past a year. An archived GitHub repo caps its own contribution at 15, since the maintainers said in as many words that they stopped.

The best single date sets the base score, then the website adjusts it: a live site adds 15 when the newest dated signal is within a year and 5 when it is older or absent, a dead one subtracts 50, and a listing a curator has already pointed at an archive snapshot, whose original URL no longer answers, is capped at 10. A homepage that loads is evidence of current work only alongside something dated and recent, so on its own it earns the reduced bonus. Reachable social links add 10 in total, however many there are.

A live site with no dated signal at all used to get a floor of 25. That floor was never a measurement, and 25 sits in the Possibly Inactive band, so a working site with no machine-readable timestamp anywhere was published as possibly inactive on no evidence. In September 2026 that was 64% of every scored listing. It now reports Unknown instead, and the breakdown says nothing dated was found rather than implying the project was measured and found wanting.

Three things count as evidence in that otherwise empty case:

- A footer copyright naming this year adds 10 and one naming last year adds 5, and either raises the score to at least 45. The site is being kept up even though nothing on it is dated. The scorer reads the footer the browser draws as well as the page's own HTML, and skips map credits.
- A listing whose "New launch?" field is filled in scores 100 for 90 days after its Launch date, the column that holds the requested launch date when a curator set one and otherwise the date the listing was submitted. After that it floors at 60 until nine months have passed. A listing whose launch date is still to come is skipped until it arrives. A launch from the last 90 days comes up for scoring before the rest of the queue and again each week, and one still at 100 when its 90 days end is rescored then. The launch rule does not apply where the site failed to answer or the address is an archive snapshot: being added in March says nothing about a domain that stopped answering in August, and the archive cap exists for that reason and was being undone by the floor.
- A page that says the thing has closed caps the score at 10 instead, the same as an archive snapshot, and outranks everything above it including a recent launch. Something added in March and closed in July was both.

The issue tracker adjusts the score by 5 either way, and only at the ends of the range: closing or merging at least half of the recent traffic adds 5, and closing none of it subtracts 5. A backlog of old issues left open on its own is worth nothing in either direction, since a project that triages carefully carries one and a project running a stale bot does not. The adjustment is small because it overlaps the issue and PR date that may already have set the base score, and because a stale bot closing everything untouched for 60 days inflates it. Telling a bot's closure from a maintainer's costs one API call per issue, which a 200-record batch cannot afford. An archived repo is skipped: nothing can be closed in one.

A social link counts for reachability only, and that is capped at 10 per listing because a page that loads says nothing about whether anything was posted to it. Posting recency is scored separately and is worth up to 55. Before the cap, three loading social pages were worth 30, enough to lift a listing with no dated signal anywhere to 45 and report it as Likely Active.

| Score | Activity status |
| --- | --- |
| 70 and above | Active |
| 45 to 69 | Likely Active |
| 20 to 44 | Possibly Inactive |
| below 20 | Inactive |
| nothing checkable | Unknown |
| nothing checkable, and the listing is a finished piece of work | Not Applicable |

The run settles a listing the scorer reports as Unknown in two ways, both from what this base knows. It records a listing as Not Applicable when it is a finished piece of work, since how recently it changed is the wrong question to ask of it. One rule decides that, here and in the curator tool: the listing is typed only Document, or it has no Type and its Format is Books. Document is the only finished type the run lists. It treats every other Type as something that runs, including Resource (a resource hub keeps growing, and many Resource listings are live tools) and any option added to the field later, so a Document with any other Type beside it doesn't count. When the scoring package marks a listing finished but its Types fail this rule, the run drops the package's N/A, keeps the score, and writes Status Active if the score is 70 or above. It writes Inactive there only when the page itself says the project has closed, because the package's check that a site is gone did not run. The run writes Not Applicable only when the Activity status field offers it. It reads the field's options at startup, which needs the token's `schema.bases:read` scope, and without the option it leaves those listings Unknown. Not Applicable writes the Activity status, score and breakdown and leaves Status as it is, because the run holds off syncing Status until scoring is solid. The run also records Not Applicable on finished pieces of work the queue never scores, anywhere in the table (typed only Document, or a book with no Type), and marks them N/A in Status as well, as the books rule does. Other listings already N/A in Status, which are curator calls or older rulings, stay as they are. A `--records` run that names a finished piece of work writes Not Applicable with no score, band or Status, or nothing at all when the field lacks the option.

Any other Unknown listing with a parent organization takes the best score among up to three of its parents, with the parent's own Activity status, and its breakdown names the parent. A parent lends its score only when its Activity status is Active or Likely Active, the run checked it in the last 180 days and that check finished, and it is not Inactive or N/A in Status, in the graveyard, or exempted by a curator. Lending goes one level only: the run passes over a parent whose own score was borrowed. The run never writes Status from a parent's score.

The run marks a borrowed score with the `score from parent` option in Internal Tags and removes the tag when the listing gets a result of its own. It writes tags in a single short request outside the scoring write, and if that request fails it logs the failure and moves on. The run also recognizes a borrowed score by the wording of its breakdown, which covers listings it scored before the tag existed. The run, the restore and the commit leave a listing's tags as they are, with a warning, when its tag list carries a name that two Internal Tags options share or an option with no name, because rewriting the list could swap one option for the other. It reads the options once per run, and when it can't read them it rewrites no tag list.

Before scoring, the run orders the batch so every listing comes after its parents in the batch, at every level, so children borrow this run's score. It then reads the parents of every listing in the batch that is Unknown or holds a borrowed score, 50 to a request. If the parent a listing borrowed from last time answers and no longer lends, the run settles the listing on its own result, even if another parent can't be read. When Airtable can't answer for a listing that already holds a borrowed score, and the parent it can't read could be the lender (on a timeout, a 429, a 5xx, or a 403, 404 or 422 on that listing's own lookup), the run keeps the borrowed score, breakdown and tag, writes only the check date and still queues the listing's own page for a reading. The listing comes round again on the next cycle. A parent missing from Airtable's answer isn't there. A 403, 404 or 422 from the lookup points to a configuration fault, such as a missing table or base, so the run also reports it as an error and ends red. A listing it deferred never counts as a failure. A 401 means the token is wrong, so the run reports it as an error and does not wait on it.

The run still queues the page of a listing with a borrowed score for the reading pass, because a closure on that page outranks the parent. It does not queue the page of a Not Applicable listing. The review shows the borrowed score a closure would replace, and the commit log records it. When a person has decided a reading but the run checked the listing again after its page was queued, `apply_adjudications.py --commit` writes nothing and drops the reading, and the listing's next check queues its current page for a fresh reading. The commit also writes nothing for a listing it cannot read. A closure or an N/A decision on a listing with a borrowed score removes the `score from parent` tag, and N/A clears the borrowed score and its band.

## What gets written to Airtable

`Liveliness score`, `Activity status`, `Last activity date`, `Last timeliness check`, `Score breakdown`, and `Status` where the reading is unambiguous. The run also edits `Networks` and `Internal Tags` for the Decade-Plus Club, as described at the end of this section.

`Score breakdown` is a plain-text account of how the score was reached, written on every run and shown to the public on the project's profile page. It names the signal that set the base score, lists the dated signals that lost to it, and gives each adjustment with its points:

```
Strongest signal: GitHub push, 8 months ago (70)
Also found: Bluesky post 30 days ago (55)
11 of the 20 issues and pull requests active in the last 6 months were closed or merged (+5)
Website is responding (+15)
1 social account reachable (+10)
Total: 100 out of 100 - Active
```

It is built as the score is calculated rather than reconstructed from the final number, which cannot be done: 70 is a 300-day-old commit on one listing and social posting plus a live site on another.

Each line carries the points actually applied rather than the points the rule nominally offers, so the figures always add up to the total. The two differ when the 100 ceiling or the 0 floor bites, and the line says so: a listing already on 100 reads `no change, the score cannot go above 100` against its social accounts, and a 35-point listing whose website is down loses `-35, because the score cannot go below 0` rather than the full 50.

The `Status` field (Active / Inactive / N/A) was under human control alone until September
2026. The scoring pass had always computed a definitive verdict and thrown it away, on purpose, until the scoring had been checked against enough edge cases to be trusted with it.

It is written now, but only at the ends of the range: `Active` at 70 and above, `Inactive` below 20, and nothing at all in between. A listing reading Likely Active or Possibly Inactive keeps whatever a curator gave it. That is what the score is for. Collapsing a middling reading into a binary is exactly the judgement this tool should not be making on its own.

`Inactive` carries a further condition, because the word means the thing is dead or unreachable rather than old. A great many listings are static resources, a guide or a dataset or a reference site, unchanged for years and perfectly usable because they are still up. A low score is the right reading of how much is happening there, and `Activity status` keeps carrying it, but it is the wrong basis for declaring the thing gone. So `Inactive` is written only where the listing cannot be reached, or where its own page says it has finished. A project announcing that it has closed is the clearest signal there is and counts on its own, however well the site still serves. Where the score is low and neither applies, the breakdown says so on the profile rather than leaving an unexplained gap.

The asymmetry is deliberate. Writing `Active` is reversible. Writing `Inactive` is not: a record whose Status is `Inactive` is skipped by the scoring queue from then on, so nothing re-scores it and a wrong ruling has no later run to correct it.

Books and documents are still marked `N/A` at the start of each run, because a book does not have activity to measure.

After scoring, the run takes every listing whose `Status` is `Inactive` out of the Decade-Plus Club network and leaves its other networks in `Networks` as they are. The club lists projects still running after ten years, and an Inactive project no longer is. The run reads Status rather than its own verdicts, so a listing a curator, a graveyard ruling or `apply_adjudications.py --commit` marked Inactive leaves the club too. A listing a curator flagged Scored wrong stays in. It logs the name of each listing it takes out and tags it `left Decade-Plus Club` in Internal Tags. When a tagged listing's `Status` is no longer `Inactive` (and isn't `N/A`), because of a Scored wrong flag or a curator's edit, the next run puts it back in the club and removes the tag. Neither a `--records` run nor a `--no-write` run touches the club.

`Website URL` is read and never written. Replacing it with an archive.org snapshot is the graveyard ruling from the dead-link triage codebook, and that ruling is written as one unit: the snapshot as `Website URL`, the Graveyard category added alongside the categories the listing already has, and `Status: Inactive`. It is only reached after relink has been ruled out, meaning a curator has checked that the project has not simply moved somewhere still live, which is the common case. A failed fetch cannot tell relink from graveyard. A scorer writing just the URL leaves a record with an archive link, no Graveyard tag and `Status: Active`, which is a state the codebook has no name for. This tool wrote that state until 2026-09-08; it no longer does.

## Pages the rules cannot settle

Some questions do not reduce to a keyword. A conference closes registration because it is about to happen; a consultation closes because it is over. Both write "closed" on the page, and a subject list that tells them apart for one gets the other wrong: a list containing "registration" retired a live conference, and removing it lost a genuinely finished initiative whose page said "Public voting closed on December 31, 2021".

Those pages need reading, and reading is a model's job. The sweep does not do it. When its wording checks find nothing and no date can be read off the page either, it writes the page to `adjudication/queue.jsonl` and carries on. That is fewer than one listing in twenty, and it is the only band where a reading changes anything, because everywhere else something deterministic has already decided.

The record is scored exactly as it would have been had no model existed, which is also what it keeps if nobody ever runs the reading pass. Nothing in the public breakdown mentions that a reading is pending: a line saying a verdict is coming would sit on the profile page forever if the pass never came.

The scheduled run writes its queue on the runner and discards it. The queue holds copies of other people's pages, and an artifact on a public repository is downloadable by anyone, so the reading pass works from the queue a local run produces instead.

### Reading the queue

`adjudicate.mjs` reads the queued pages with a local model, using CTFG-curator's `lib/local-llm.mjs` unchanged: it confirms the model is already resident with a window big enough for the prompt plus the reply, spreads calls across however many instances are loaded, and never loads or unloads anything, because the host is shared. `CTFG_LLM_BASE_URL` and `CTFG_LLM_MODEL` say which host and which model.

```sh
node adjudicate.mjs status                  # what is queued, ruled and measured
node adjudicate.mjs rule                    # → adjudication/verdicts.jsonl
node adjudicate.mjs rule --dry              # print the rulings, write nothing
```

One page per request, never batched. The page text is the whole prompt and the queue is in the hundreds, so a batch that came back covering three of four pages would cost more to detect than the requests it saved. A page too long for the loaded window is left in the queue rather than truncated, and a reply that will not parse leaves its page unruled, which is the same outcome as never having asked.

Set `CTFG_LOCAL_LLM` if the CTFG-curator checkout is not a sibling directory.

### The eval comes first

`rule` refuses to run until an eval exists for the model it is about to use, covering at least 25 labelled pages. A verdict nobody has measured reads the same as a measured one once it is in the ledger, which is the reason for the order.

```sh
python timeliness_check.py --no-write       # score and queue, send nothing to Airtable
node adjudicate.mjs sample --n 35           # → eval/adjudication-set.jsonl, unlabelled
# label each row: finished, running or unclear
node adjudicate.mjs eval                    # → eval/adjudication-eval.json
```

The sample is a blind draw from what the sweep actually queued, not a hand-picked set: picking the interesting pages measures the interesting pages. Label each row from the page text stored in it rather than by opening the site, because that text is what the model is given.

The eval reports agreement overall, and separately the number that decides whether any of this is usable: how often the model said "finished" about a project that had not finished. The costs are not symmetrical. An "unclear" that should have been "finished" leaves a listing scored exactly as it is scored today. A "finished" on a live project is a proposal to retire it.

The eval's results are committed, along with `eval/README.md`, which records how each page was labelled and what the measurement does and does not cover. The set itself is not, and neither are the queue or the ledgers. All three hold copies of other people's pages or a record of one machine's runs, and what this repository publishes is the method rather than the material. The cost is that the headline numbers cannot be recomputed from here, so `eval/README.md` has to carry enough about the labelling to be read on its own.

As measured on 2026-09-16, `openai/gpt-oss-120b` agreed with the label on 27 of 35 pages and said "finished" zero times, so it raised no false alarms. It also caught nothing, because not one page in that draw had finished. Recall is unmeasured and `eval/README.md` says what it would take to measure it.

### What a ruling changes

```sh
python apply_adjudications.py               # triage, writes no record
python apply_adjudications.py --commit      # write the accepted readings
```

A "running" or "unclear" ruling changes nothing and is resolved without a request. The sweep already scored that record as though no reading existed, and the reading agrees there is nothing to add.

A "finished" ruling caps the score at `CLOSED_CAP`, which puts `Status` at Inactive, and an Inactive record is skipped by every later run. Nothing comes back to re-score it, so a wrong one stays wrong with nothing to correct it. Those rulings go to `adjudication/review.jsonl` with `decision: null` for a person to set to `accept` or `reject`, and `--commit` writes only the accepted ones. A page the scorer flagged as the listing's own shutdown notice (its `notice_url` is set) goes to `review.jsonl` too, whatever the reading said, with the notice address shown, because a notice that says the work continues elsewhere often reads as running. Triage does not ask again about a notice a person rejected, for as long as that rejection stands, unless a later reading says finished. Only a rejection of that notice counts: a rejected reading of the listing's own page never silences a notice it later redirects to. The reading pass reads a listing again when it redirects to a notice its last ruling did not cover, and a notice the model cannot read (too long for the window, or a failed call) goes to a person marked unread rather than waiting in the queue. The next run reads a notice again when its model call failed, up to two failed calls in all and never once a person has accepted or rejected it. After that it stays on the review list once, unread, with no further rows. A notice too long for the window is not read again. A notice page the scorer could not read never reaches the queue: the listing stays Unknown rather than borrowing its parent organization's score. The breakdown it writes says the finding came from a reading rather than from a wording match, so a project disputing it knows what to argue with.

## Dead links are not triaged here

A dead link is four situations in the codebook and each gets a different ruling: skip a mirror or fork, relink a project that moved, graveyard a project that is gone from everywhere, or leave a link that is actually fine (a redirect, a slow host, a 403 from a bot check). This tool scores recency and reachability. It does not choose between those four, and a low score is not a graveyard ruling. Triage lives with the curator tooling.

## Records that are skipped

The run skips a record when its `Status` is already Inactive or N/A, when it has no categories, when its category is graveyard, or when it is a finished piece of work by the rule above. The run still scores an organization that published a report. It also skips a record a curator marked exempt with False inactive, and a record a curator flagged `Scored wrong`, which the next run's restore handles.

## The profile page widget

`liveliness-embed-snippet.html` is the meter shown on each project's profile page: a gradient strip from grey to green with a marker at the score, the last activity date, the breakdown above, and the date of the last check. It is a single self-contained file pasted into a Softr custom-code block or into the page's own header code, and this repo holds the source of truth for it. See the comment at the top of the file for what the block has to expose.

Pasted into header code the browser leaves the widget at the top of the body, above every block, so it moves itself under the first Item details block that appears and waits for one, since blocks arrive after the script runs. A widget already sitting inside a block is left where it is.

Three states it deliberately does not present as an ordinary score. A record with **False inactive** ticked carries a curator's verdict rather than a measured score, so the widget says so instead of drawing a bar. A record reporting Unknown shows "Not enough to tell" with no number and no marker, and gives the reasons underneath: the scorer clears the score on purpose in that case, so a missing score there is a verdict rather than a gap. Only a record never checked at all renders nothing.

## Correcting a wrong verdict

The algorithm gets listings wrong, usually by calling a live site dead when a single request failed. Two Airtable fields fix that, and the curator only needs the first one.

**To report a wrong score,** set the listing's `Activity status` to `Scored wrong`.

The next run picks it up and:

1. Sets `Activity status` and `Status` to Active. The flag means the project is running and the algorithm said otherwise. To mark a project dead, set `Status` to Inactive instead.
2. Sets `Liveliness score` to 100.
3. Ticks the **False inactive** checkbox.

That checkbox is what makes the correction stick. Any record carrying it is skipped by every later run, so nothing overwrites the restored value. Without it the next day's run would re-score the listing and write the same wrong verdict back. To put a listing back under the algorithm, untick it.

Corrections are listed at the top of the run log:

```
Restoring 1 wrongly scored record(s)...
  Example Project → Active, score 100 (was scored 0; exempt from future checks)
```

## Running it locally

`feedparser` is required, not optional. Without it every blog check returns nothing, so a project that posts weekly is scored as having no blog and that verdict is written to Airtable. The script refuses to start rather than scoring around a missing checker. On a PEP 668 system Python it will not install globally, so use a venv:

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python timeliness_check.py
```

```sh
pip install -r requirements.txt
export AIRTABLE_PAT=...        # required
export AIRTABLE_BASE_ID=...    # required, the directory's Airtable base
export LINKS_API_TOKEN=...     # required, reads the listing's links
export GITHUB_TOKEN=...        # optional, raises the GitHub rate limit
export YOUTUBE_API_KEY=...     # optional, enables YouTube post dates

python timeliness_check.py                       # next batch of 200
python timeliness_check.py --records recABC123   # named records only
python timeliness_check.py --no-write            # score and queue, write nothing
```

The first two write to Airtable; `--no-write` is how a batch of real pages is collected for the eval set without a run landing on 200 live listings. `check_record.py` is the diagnostic counterpart: it prints every signal found for one listing and writes nothing, so it is the one to reach for when a score looks wrong. It takes no arguments: copy `check_record.example.json` to `check_record.local.json` and fill in the listing's record ID and URLs before running it. The local file is gitignored. `.env.example` lists the environment variables.

## Licence

MIT, see `LICENSE`.
