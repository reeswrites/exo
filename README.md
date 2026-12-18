# Exo

**A personal context layer for agentic life systems.**

Exo — short for *exocortex*, the part of your thinking that lives outside your
head — is one record of a life, in a shape you own. Everything you consume,
everything you write, and everything a machine concluded from the two, in one
place with one SQL surface across it.

A filtered copy of that record is published to a **read-only MCP server**, so
whatever assistant is in front of you can use it as context — without that
assistant's vendor coming to own the record.

```
loaders ─────────▶   the record   ─────────▶   the surface
what reaches it    what it holds          what it exposes
(one per source,   (tier zones, one       (a fixed set of named
 each writes one    SQL surface, one        questions, read-only
 zone)              wall)                   by construction)
```

## Why

You should own your personal context, your operational knowledge and your
memory as far as you can. That is what makes them portable, and it is the only
thing that makes fine-grained privacy possible at all.

- **You own the routine without owning the scheduler.** Self-hosting everything
  is admirable and not pain-free; sometimes someone else's infrastructure is the
  right answer. What should not move is the record.
- **No platform lock-in, no model lock-in.** The record is parquet and markdown
  on your disk — or, where you write somewhere with a live API such as Notion,
  a rebuildable index of it (ADR-0029). The surface is MCP, which every
  assistant speaks.
- **Meet you where you work.** A centralised store reachable over MCP means the
  same context reaches your terminal agent, your editor and your phone.

This exists because the alternative is a dozen silos that each know a tenth of
you and none of which will give it back.

## What it actually does

**Loaders** pull your data out of the silos it is trapped in: Last.fm,
Letterboxd, Goodreads, Untappd, Trakt, MyAnimeList, Raindrop, your Claude and
ChatGPT exports, your markdown notes, your published writing, your git repos.
Each loader writes exactly one zone and nothing else.

**Notes get their own front door**, because notes are the one thing that keeps
changing address. `exo ingest-notes` reads a *note source* — Apple Notes, a
Notion export, a directory of text files, a blob on standard input — and lands
each note as markdown you own, with the frontmatter the record reads (ADR-0017):

```bash
exo ingest-notes notion                     # the API, incremental, nightly-safe
exo ingest-notes notion --from Export.zip   # or an export, offline
exo ingest-notes files  --from ~/writing
pbpaste | exo ingest-notes files --from -   # a blob; its first line is the title
```

`files` covers more than it sounds like: a directory of markdown is the format
the engine has read since ADR-0001, so **an Obsidian vault needs no adapter** —
its dot-directories, attachments, bare-date daily notes and `tags:` properties
are all handled. Adding a genuinely new source is one small module, and
everything downstream — atoms, vectors, both publication axes, the read surface —
never learns which one it was. [docs/notes-sources.md](docs/notes-sources.md) is
the how-to.

**Or the original stays upstream.** Where you write in Notion and the API can
re-read it, Notion can be declared the original (ADR-0029): `exo
fetch-notion-writing` reads every page the integration sees into a cache, nothing
is landed as a file, and T1 is an index of the pages that a rebuild throws away
and remakes. Writes happen in Notion, never through Exo. A source with no live
upstream — an Apple Notes archive, a folder of markdown — keeps its landed tree
as the original.

**A page can hold several voices** (ADR-0036). In Notion, a quote block whose
first line is `[!<owner.voice>]`, `[!<owner.voice>-edited]`, `[!claude] model ·
date · link` (or `[!ai]`) or `[!quote] source` labels that block and everything
under it. A page with any label, and every page whose verdict is mixed, is cut
into `t1_span` rows — one per block, each with its voice — and grounds only
through the owner's spans; on a mixed or ai page an owner label counts only once
its words are found verbatim in his chat turns or human pages. Unlabeled blocks
take the page verdict: his on a human page, Claude's on an ai page, `unknown`
(never his) on a mixed page. A mixed page stays listed and searchable, marked
`mixed`, but never grounds and is never quoted as yours. A page with no labels
reads exactly as before. Spans need the page's block outline, which the fetch
caches beside the body; a mixed page cached before outlines existed is re-read
once on the next fetch to get one (about 1,300 Notion requests the first time,
none after), so labels you add to it can count.
`t1_span` is held until you declare otherwise.

**A migration stamp is not a date** (ADR-0039). Pages moved into Notion from
another workspace carry the move as their created_time — every one of them the
same day. Declare that move in `exo.toml` and those pages are indexed **undated**
(`created` absent, `created_basis = "import"`) instead of looking like that
day's writing:

```toml
[notion_writing]
import_windows = [["2030-01-15T00:00:00Z", "2030-01-16T00:00:00Z"]]  # [start, end) of created_time
importer_ids = ["<user id the move ran as>"]   # optional; narrows the window to that user
created_overrides = "notion-dates.json"        # optional; the default
```

Where you know better, `notion-dates.json` (instance root) dates a page by its
Notion id: `{"<page id>": {"created": "2020-06-01", "basis": "path", "note":
"…"}}`, or `"created_approx": "2020"` when all you have is a year or a bound
(the note stays undated, the approximation is kept beside it). An override wins
over every other source and is labeled `override`.

**Nothing a model wrote about you rides along with a chat** (ADR-0040). Served
chat topics carry their title, their counts and your own closing words — no
summary. The small-model distillations `summarize-threads` used to write were
third-person accounts of you ("They decided to …"), which is the one kind of
text the surface promises never to hand out; the command is now a no-op and
`publish` no longer reads its cache. `summary` and `summary_by` remain in the
projection, always null, so a worker deployed before the change keeps working.
The held `cache_thread_candidates` view is retired too: nothing reads it.

**Standing memories are a zone of their own** (ADR-0030). One fact, preference
or decision about you per row of a Notion database, with a Status you set:
**Pending** rows are proposals (an assistant's memory import, a chat digest, an
in-chat "remember this"), held and never grounds; **Confirmed** rows are yours —
confirming is authorship — and are the only ones that can be served;
**Superseded** rows are history. `exo fetch-memories` reads it into `t1_memory`;
the brief carries a *Standing memories* section and the `memories` tool searches
them.

**Links come in two tiers that never blur** (ADR-0032). `t1_link` holds the
links you made — Notion relations, `[[wiki]]` and pasted page links,
Supersedes, suggestions you accepted — and grounds. `t2_link` holds similarity
edges a machine suggests, never grounds and rebuilt on every derive. The
`neighbors` tool walks both and lets a path cross at most one suggested edge;
an edge is published only if both its ends are.

**The embedder reads your words, not the markup** (ADR-0038). Every text is
normalized before it is embedded — images become their alt text, links
`text (domain)`, bare URLs their domain, markdown and Notion export syntax
goes — and capped after. Only the model's input changes: stored notes and
atoms stay exactly as written. An atom is embedded under its note's title, and
a suggested link scores two notes by their best-matching chunks (whole note or
any atom), so a paragraph two long notes share is found even past the cap.

**`against` looks for pushback in your own record** (ADR-0033). Given a
claim, it re-ranks what `whats_relevant` retrieves by text cues — revision,
correction, open questions, contrast, and later notes on the same topic — and
returns verbatim excerpts with a `why` naming the cue. It is `derived`: the
selection is a machine's, the words are yours, and the calling agent judges
whether a row actually disagrees. A sentence copied into several notes comes
back once, with `also_in` naming the other notes. A note you linked as
replacing an earlier view (a Supersedes link) counts as a revision, and a
match on a view you have since replaced brings back the one that replaced it.
`>`-quoted lines are never cued on or excerpted. An empty answer is not
agreement; the record holds almost no outside views.

**`context_for` is the first call for an idea** (ADR-0034). Given a few
keywords, a question or a quote, one call returns what associating it with the
record needs: your notes and posts (verbatim, `authored`), other people's
words from your saves (labelled others'), tensions from `against`'s ranker
(`derived`), notes linked to the top hit (`neighbors`), and your open questions
on it. Each row appears once and every section says whose words it holds.
`depth: quick` is small and stays in the record; `depth: full` is bigger and
tells the caller to search the web for outside views itself. It is for
*associating*, not concluding: the agent points out connections and may pitch
one, and the thinking stays yours. Empty sections do not mean nobody disagrees.
A tension needs its cue in a sentence naming the idea's words; each note's
excerpt is its best quotable span (header, quoted and placeholder lines are
skipped); a linked page with the same title as a note shown is left out as a
copy. The record is published nightly, so today's chats are not in it: search
past chats for those.

**`context_for` searches a topic, not the caller's guess** (ADR-0042). An
agent that writes its guess into the query ("therapists charging $300") gets
back what agrees with the guess, and every excerpt still checks out. So the
description asks for a neutral topic, and an optional `counter` (the opposite
view, in the caller's words) retrieves tensions around that too; those rows
carry `via: "counter"`, and `notes` stays what sits near the idea. Without a
counter, an `idea` carrying a number or an assertion ("is", "should",
"proves", "resists") gets a `note` saying so. It advises; it does not refuse.

**A dropped film is a film with a status** (ADR-0043). A film started and
abandoned is in no Letterboxd export, so "have I seen X?" said "not in the
record" and it got recommended back. `fetch-letterboxd-dropped` reads a
"didn't finish" list the owner keeps; each film lands in `t0_film` with
`status: 'dropped'`, no date and no rating. `ratings(title:)` returns the
status, `ratings(dropped:true)` lists them, and `consumption`/`medium` count
them apart from what was watched.

**Heard is not only what scrobbled** (ADR-0044). `unheard` drops what Last.fm
saw played, so a record heard on a friend's speaker came back as unheard.
`fetch-heard` reads a small Notion database (Album, Artist, Marked, Source) an
assistant can add a row to from a chat, and the pool drops those records on
the same loose match. The pool also leaves singles and EPs out: a title marked
"- Single"/"- EP", a `single`/`ep` tag, or a track list under five tracks (or
under twenty minutes and eight tracks); a release with no track list yet stays.

**The brief is a tool as well as a resource** (ADR-0041). The standing
context — who you are, hard constraints, rhythm, what the surface can answer —
is the `exo://brief` resource and the no-argument `brief` tool, both reading the
same published `brief.md`. The server tells a client to call `brief` first, once
per chat. The tool exists because hosted clients let you always-allow a tool but
gate every resource read, so the one thing meant to load unconditionally asked
for permission every time.

**The record** keeps them separated by *who may write*, not by what the data is:

| tier | what it is | written by |
|---|---|---|
| **T0** consumption | what the world recorded about you — scrobbles, ratings, saves | loaders only |
| **T1** authored | your words: notes, posts, verdicts, recipes, tasks, confirmed memories, links you made | you, by hand |
| **T2** derived | what a machine concluded: atoms, vectors, affinities, suggested links | derivation only |

Derivation reads T0 and T1 and **physically cannot see T2** — the profile it
reads through has no T2 views at all. So T2 always regenerates from ground
truth, and `exo verify` proves it by deriving twice and comparing digests.
Machine output never becomes machine input.

**The surface** publishes a *physically separate* copy containing only rows you
declared publishable. Held material is absent from the published files, not
filtered at read time, so no bug downstream and no injected instruction can
reach it. The policy is fail-closed: an undeclared zone fails the build rather
than defaulting either way.

**The surface is also modular.** An instance offers a subset of the engine's
tools, resolved when you publish (ADR-0020). A tool whose zones you hold retires
itself rather than being advertised and then failing on a table that is not
there; `[tools]` in `exo.toml` switches off the rest by domain or by name. That
second lever is for when something else you connect answers the question better
— because Exo is not meant to be the only MCP server you run:

```toml
[tools]
domains = ["mind", "workshop"]   # specialise this instance
disable = ["recipes"]            # a peer answers this one better

[peers]
sources = { notion = "Notion" }  # these notes are also live over there
```

A **peer** is a server you also connect that holds the same material live. Exo
keeps serving it — the filed, indexed, publication-graded copy is the half it is
good at — and says on the row which peer holds the current one, so an assistant
reading both can tell one note from two instead of quoting the same paragraph
twice. What to do about it is the agent's call, not ours (ADR-0013).

## The engine and your instance

This repository is the **engine**. It holds no data and never will.

Your data, your config and your own loaders live in an **instance** — a
separate, private directory (usually its own private repo) that the engine
finds through `$EXO_HOME`:

```
your-instance/
  exo.toml              who you are, where your inputs live
  serve-manifest.json    what may leave this machine
  raw/                   your exports and mirrors
  notes/                 notes you own, landed by `exo ingest-notes`
  zones/                 the record itself
  plugins/               loaders only you could have
  items/                 your tasks, habits, slots
  procedures/            how you do a recurring thing, by hand
```

A loader ships in the engine if its input is a **format** — a Last.fm export, a
folder of markdown, a directory of git repos. Anyone can hold one of those. A
loader belongs in your instance if its input is a **place**: your city's venue
calendars, your sibling repos, your blog. The test is not how specific the code
is; it is whether a stranger could hold that input at all.

### Your day

Habits, slots and glances count by the calendar day you are on, not the UTC
date. Tell the instance your zone in `exo.toml` (or `EXO_TZ`, which wins):

```toml
[owner]
timezone = "America/New_York"   # any IANA zone name
```

Unset, the day is this machine's zone — fine on a laptop, wrong on a cloud
runner, whose zone is UTC. Event timestamps are always UTC; only the day moves
([ADR-0037](docs/adr/0037-the-owners-day-is-in-the-owners-timezone.md)). The
same setting pins the clock fetchers render scrobble and check-in times in.

## Start

```bash
uv sync
uv run exo init ~/my-exo        # scaffold an instance
export EXO_HOME=~/my-exo
# drop your exports into $EXO_HOME/raw/exports/, then:
uv run exo rebuild              # ingest -> index -> derive -> catalog
uv run exo query "SELECT artist, count(*) FROM t0_music GROUP BY 1 ORDER BY 2 DESC LIMIT 10"
uv run exo publish --dry-run    # what would leave, and what is held back
```

Sources with an API or feed are pulled into `raw/` by fetch commands rather
than read at ingest, so a rebuild stays offline. Credentials come from
`~/.config/exo/secrets/env`; each fetch keeps its existing cache rather than
overwrite it with an empty or shrunken answer:

```bash
uv run exo fetch-lastfm         # scrobbles (LASTFM_API_KEY, LASTFM_USER)
uv run exo fetch-album-pool     # records not yet played, for `unheard`: top albums
                                #   of the most-played acts and densest scenes,
                                #   with track lists so singles/EPs are left out
uv run exo fetch-letterboxd     # film diary (RSS window)
uv run exo fetch-letterboxd-dropped  # a "didn't finish" list, whole (LETTERBOXD_USER,
                                #   LETTERBOXD_DROPPED_LIST = the list's slug; ADR-0043)
uv run exo fetch-untappd        # check-ins (RSS window)
uv run exo fetch-goodreads      # shelves (GOODREADS_USER_ID) — Goodreads retired
                                #   its RSS in late 2026; this now 404s
uv run exo fetch-reading-log    # books from a Notion database that replaces it
uv run exo fetch-raindrop       # every bookmark, with notes and excerpts (RAINDROP_TOKEN)
uv run exo fetch-attention-threads  # threads of thinking, from a Notion database
                                #   (NOTION_TOKEN, READING_LOG_DATABASE_ID);
                                #   Goodreads-seeded rows keep their ids
uv run exo fetch-notion-writing # every Notion page the integration sees, as an
                                #   index of the original (ADR-0029; NOTION_TOKEN)
uv run exo fetch-heard          # records heard outside Last.fm, from a Notion
                                #   database, kept out of `unheard` (ADR-0044;
                                #   EXO_HEARD_DATABASE or [heard] database)
uv run exo fetch-memories       # standing memories, one confirmed line per row,
                                #   from a Notion database (ADR-0030;
                                #   EXO_MEMORIES_DATABASE or [memories] database)
uv run exo fetch-trakt          # TV + anime watches (TRAKT_CLIENT_ID; a secret
                                #   only for legacy apps; tokens in
                                #   secrets/trakt-tokens.json)
uv run exo trakt-auth           # one-time device-code login for fetch-trakt
```

The templates `exo init` copies are [exo/templates/](exo/templates/) — read
them before you edit the copies.

## Reach it from your phone

The point of the read surface is that the record answers when you are nowhere
near the machine holding it. [worker/](worker/) is a Cloudflare Worker speaking
MCP over HTTP — read-only permanently, serving only the publication bundle — and
[worker/README.md](worker/README.md) walks through standing it up and connecting
an assistant to it — Claude Code or any client that sends a header, and
claude.ai or ChatGPT through the OAuth door (ADR-0021):

```sh
cd worker
cp wrangler.example.toml wrangler.toml       # your database id, your buckets, your name
npx wrangler d1 create exo                   # + r2 bucket create exo-vectors
npx wrangler deploy
npx wrangler secret put AUTH_TOKEN           # openssl rand -hex 32
```

then publish a bundle into it (`exo publish --cf`, then `import.sh`, which writes
only the tables and rows that changed, new scrobbles included — ADR-0026), and give
your client the Worker's URL and that token. Any MCP client works the same way;
which one is in front of you is the client's business, not the record's
(ADR-0013, ADR-0031).

Then read [CONTEXT.md](CONTEXT.md) — it is the vocabulary, and the rest of the
repo assumes it.

## Teach the assistant to read it

[skills/](skills/) holds instructions for the assistant at the other end —
markdown you copy into your client. They are not part of the record and not part
of a bundle; they exist because a surface that returns true rows still affords a
short list of false statements, and the facets on each tool predict exactly
which ones (ADR-0015). A saved link read as something they consumed. A rating
reported without its scale. A machine's conclusion quoted as the owner's
sentence.

A skill is the engine's half of that and holds nothing about any particular
owner. The half that *is* about you — your Sunday, your other MCP server, your
checklist — is a **procedure**, written by hand in your instance and published
as a resource (ADR-0016). Same test as loaders: format here, place there
(ADR-0027).

## Honest limits

- **The startup cost is real.** This is a tool for someone who already keeps
  notes, already exports their data, and already wanted this. It will not
  bootstrap the habit for you.
- **Loaders break.** They read other people's export formats and scrape other
  people's pages. Each one keeps its last good file rather than overwriting it
  with a failure, but a rotted loader is a matter of when.
- **It is a second brain underneath.** A personal wiki, loaders for consumption
  data and archives, some distillation on top. The novel part is not any one of
  those; it is that they share one record with one publication boundary.
- **The chat-export loader is a pocket knife.** It normalises Claude and ChatGPT
  exports into one shape, which is useful whether or not you want the rest of
  this.

## The decisions

Every non-obvious choice has an ADR in [docs/adr](docs/adr). The load-bearing
ones:

| | |
|---|---|
| [0001](docs/adr/0001-duckdb-catalog-over-tier-native-files.md) | a DuckDB catalog over tier-native files, and the wall |
| [0005](docs/adr/0005-split-the-etl-laptop-ingests-cloud-rebuilds.md) | split the ETL: the laptop ingests, the cloud rebuilds |
| [0006](docs/adr/0006-the-remote-read-surface-is-permanently-read-only.md) | the remote read surface is permanently read-only |
| [0007](docs/adr/0007-bound-the-blast-radius-of-an-injected-read.md) | bound the blast radius of an injected read |
| [0014](docs/adr/0014-the-code-is-public-the-instance-is-private.md) | the code is public, the instance is private |
| [0016](docs/adr/0016-procedures-are-resources-not-tools.md) | a procedure is a resource, not a tool |
| [0017](docs/adr/0017-a-note-source-is-an-adapter.md) | a note source is an adapter, and the note file is the contract |
| [0018](docs/adr/0018-the-notes-tree-is-the-original-and-the-bucket-is-a-mirror.md) | the notes tree is the original; the bucket is a mirror — partly superseded by 0029 |
| [0019](docs/adr/0019-publicity-is-an-axis-not-an-adjective.md) | publicity is an axis, not an adjective |
| [0020](docs/adr/0020-the-surface-is-modular-and-a-peer-is-not-a-competitor.md) | the surface is modular, and a peer is not a competitor |
| [0024](docs/adr/0024-a-denominator-is-a-source.md) | a denominator is a source, not a calculation |
| [0027](docs/adr/0027-a-skill-ships-with-the-engine-a-procedure-belongs-to-the-owner.md) | a skill ships with the engine; a procedure belongs to the owner |
| [0028](docs/adr/0028-the-caller-changed-so-the-caps-move.md) | the caller changed, so the caps move |
| [0029](docs/adr/0029-the-original-can-live-upstream-and-the-record-is-an-index-of-it.md) | the original can live upstream, and the record is an index of it |
| [0030](docs/adr/0030-a-memory-is-a-row-and-confirming-it-is-authorship.md) | a memory is a row, and confirming it is authorship |
| [0031](docs/adr/0031-the-agent-changed-the-data-layer-did-not.md) | the agent changed; the data layer did not |
| [0032](docs/adr/0032-a-link-the-owner-made-is-not-a-link-a-machine-suggests.md) | a link the owner made is not a link a machine suggests |
| [0033](docs/adr/0033-against-looks-for-pushback-and-the-agent-judges-it.md) | `against` looks for pushback in the record, and the agent judges it |
| [0034](docs/adr/0034-context-for-joins-what-associating-needs-and-the-owner-thinks.md) | `context_for` joins what associating needs; the owner does the thinking |
| [0036](docs/adr/0036-a-page-can-hold-several-voices-the-block-span-is-the-unit-of-authorship.md) | a page can hold several voices; the block span is the unit of authorship |
| [0037](docs/adr/0037-the-owners-day-is-in-the-owners-timezone.md) | the owner's day is in the owner's timezone; timestamps stay UTC |
| [0038](docs/adr/0038-the-embedder-reads-the-words-not-the-markup.md) | the embedder reads the words, not the markup; stored text stays verbatim |
| [0039](docs/adr/0039-a-migration-stamp-is-not-a-date.md) | a migration stamp is not a date; an undated note is absent from the timeline, not filed under the move |
| [0040](docs/adr/0040-a-small-models-account-of-the-owner-does-not-leave.md) | a small model's account of the owner does not leave; chat topics carry no machine summary |
| [0041](docs/adr/0041-the-brief-is-also-a-tool.md) | the brief is also a tool, because a client can always-allow a tool and not a resource |
| [0042](docs/adr/0042-context-for-searches-a-topic-not-the-callers-guess.md) | `context_for` searches a topic, not the caller's guess, and takes a counter |

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) first — particularly the part about
never putting personal data in this repository, including your own, and the
list of small-looking changes that re-mint every id in a running instance.

MIT.
