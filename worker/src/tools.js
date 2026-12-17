/**
 * The tool surface — which is the security boundary (ADR-0007).
 *
 * There is no general-purpose tool here, and there must never be: no raw SQL, no
 * id-lookup loop, no cursor that can walk the full set. Every tool is a fixed,
 * named question with a bounded answer, so adding one is a decision about
 * exposure rather than a feature increment.
 *
 * Caps: at most MAX_ROWS rows AND MAX_BYTES of payload, whichever binds first
 * (ADR-0007, as moved by ADR-0019 and ADR-0028).
 * The point is not to make exfiltration impossible — an authenticated caller is
 * indistinguishable from an injected one, and a patient one simply loops. The
 * point is to convert "one quiet call takes everything" into "hundreds of calls,
 * visibly", which is only worth anything if wh_audit is actually read.
 *
 * 16KB, not the 4KB this started at: that number was sized to what a chat turn
 * could hold, and this is a context layer for assistants generally. 16KB returns
 * ~99% of notes whole and still makes a full-corpus pull ~250 logged calls.
 */
import { search, embed, scoreWithin } from "./search.js";
import { peerFor } from "./surface.js";

/**
 * The row cap follows the publicity axis; the byte cap does not (ADR-0019 §5).
 *
 * They arrived in one sentence and do different jobs. The ROW cap bounds how
 * much of the corpus one call takes — that is ADR-0007's blast radius, and blast
 * radius is what an injected read takes *that it could not otherwise get*. For
 * the blog that quantity is zero: an attacker who wants it fetches the sitemap.
 * The BYTE cap bounds how much of the caller's context one answer eats, which is
 * true regardless of who may read the rows, so it does not move.
 *
 * Raised, never removed, and never unaudited — a public row is not a collected
 * one, and nobody has ever joined a year of public check-ins into a movement
 * pattern before this surface made it one call.
 *
 * In practice MAX_BYTES usually binds first anyway; these ceilings matter for
 * narrow rows — titles, artists, slugs — which is exactly where twenty was most
 * obviously too few.
 */
// ADR-0028 (2026-11-24): private 20 -> 50 once the outbound step became
// approval-gated; profile and published 100/200 -> 1,000, which in practice
// leaves only the byte budget. Finite only because probe() feeds a SQL LIMIT.
export const ROW_CAP = { private: 50, profile: 1000, published: 1000 };

// The floor, and the default for anything ungraded. Kept under its old name
// because it is load-bearing in tests and in ADR-0007's text.
export const MAX_ROWS = ROW_CAP.private;
export const MAX_BYTES = 16384;

/**
 * How many rows this call may return: the grade's ceiling, lowered by whatever
 * the caller asked for and by whatever the tool caps itself at.
 *
 * `limit` only ever narrows. A caller asking for 500 rows of private material
 * gets twenty, and one asking for five gets five — the parameter exists so an
 * agent can spend less of its context, never so it can spend more of the corpus.
 */
export function pageSize(ctx, own = Infinity) {
  const ceiling = Math.min(own, ROW_CAP[ctx?.exposure] ?? ROW_CAP.private);
  const asked = Number.isInteger(ctx?.limit) && ctx.limit > 0 ? ctx.limit : ceiling;
  return Math.max(1, Math.min(asked, ceiling));
}

/**
 * Ask a query for one row PAST the cap.
 *
 * Without it a tool cannot tell "that is all of them" from "there are four
 * hundred more": every SQL tool here bound its LIMIT to MAX_ROWS and then handed
 * the result to `cap`, so `cap` never saw a row it had to drop and the count it
 * reported was the count it was given. `truncated to 20 of 20` is not a fact
 * about the corpus, and an assistant reading it concluded the shelf was twenty
 * books long.
 *
 * One extra row, thrown away after it has been counted. `cap` recognises it by
 * arithmetic — more rows arrived than fit — so nothing has to be flagged.
 */
export const probe = (ctx, own) => pageSize(ctx, own) + 1;

/** Trim to the caps, and say so, so a client never mistakes truncation for exhaustion. */
/**
 * The live URL of a published post, as a spreadable fragment.
 *
 * The permalink is a pure function of the slug, so the link costs no round
 * trip — but the shape of it is an instance fact, not an engine one, and an
 * instance with no blog must produce no url key at all rather than a broken one.
 */
export const postUrl = (env, slug) =>
  env.BLOG_URL_TEMPLATE ? { url: env.BLOG_URL_TEMPLATE.replace("{slug}", slug) } : {};

export function cap(rows, ctx, own) {
  // `own` is a tool's private ceiling — ratings shows five per medium — so it
  // detects ITS overflow rather than the global one.
  const limit = pageSize(ctx, own);
  const out = [];
  let bytes = 0;
  let byteBound = false;

  for (const r of rows.slice(0, limit)) {
    const size = JSON.stringify(r).length;
    if (bytes + size > MAX_BYTES) { byteBound = true; break; }
    out.push(r);
    bytes += size;
  }
  // More arrived than fit. Whether that is the probe row or the twenty-first of
  // four hundred, the fact a caller needs is the same: this is not all of it.
  const has_more = rows.length > out.length;

  return {
    rows: out,
    // Structured, not only prose. The old note carried both numbers inside a
    // sentence, which meant a model had to parse English to learn whether it had
    // seen everything — and parse it correctly, every time, to avoid answering a
    // question about four hundred books from twenty.
    returned_count: out.length,
    has_more,
    // A single row too large to emit is a different fact from a list too long,
    // and the generic advice is wrong for it: there is nothing to narrow. Say
    // which happened, so the audit log distinguishes a big answer from a bug.
    ...(has_more
      ? {
          note:
            out.length === 0 && rows.length === 1
              ? `the one row matched exceeded the ${MAX_BYTES}-byte cap and was withheld — the tool that built it did not budget for its own envelope`
              : byteBound
                ? `${out.length} rows fit the ${MAX_BYTES}-byte budget and more matched — ask a narrower question`
                : `showing ${out.length}; more matched — ask a narrower question rather than paging`,
        }
      : {}),
  };
}

/**
 * Which axis a list came back on — the caller's choice, out of what the tool holds.
 *
 * Every ORDER BY on this surface is over a measured fact and none of them rank
 * by preference (ADR-0013 §1). That invariant says nothing about WHICH measured
 * fact, and a tool that hardcodes one of the two it holds answers half its
 * questions: `ratings` sorted by rating and could not say what was watched
 * lately, `reviews` sorted by recency with no way to reach the best-argued ones,
 * `places` sorted by rating and did not return the visit date at all. In every
 * case the other axis was already sitting in the row.
 *
 * One vocabulary across the surface, so a caller learns it once:
 *
 *   recent   newest first — the default wherever the record carries a date
 *   oldest   the same axis reversed, for what has been sitting
 *   rated    the owner's own rating, highest first
 *   played   how often they actually reached for it
 *
 * A tool advertises only the axes its rows can answer, and the FIRST key of the
 * map is its default. The chosen name rides back on the answer, because a
 * truncated list means something different on each axis: twenty films by rating
 * are the best twenty of 720, twenty by recency are the last twenty, and
 * `has_more` cannot tell those apart. An assistant should not have to infer it
 * from the shape of the rows.
 *
 * The SQL never comes from the caller. `asked` only ever picks a key out of a
 * map written here, and an unrecognised one falls back to the default and says
 * so rather than failing the call — a misspelled sort is not worth an error, but
 * it is worth not lying about.
 */
export function ordering(asked, axes) {
  const names = Object.keys(axes);
  const want = typeof asked === "string" ? asked.trim().toLowerCase() : "";
  const chosen = names.includes(want) ? want : names[0];
  return {
    order: chosen,
    sql: axes[chosen],
    ...(want && want !== chosen
      ? { note: `no order called '${want}' — sorted by ${chosen}; this tool offers ${names.join(", ")}` }
      : {}),
  };
}

/** Stamp the axis onto an answer, folding any complaint into the note already there. */
export const ordered = (out, by) => ({
  ...out,
  order: by.order,
  ...(by.note ? { note: [out.note, by.note].filter(Boolean).join(" · ") } : {}),
});


/**
 * Fill a list field against what the row will ACTUALLY serialise to.
 *
 * Measuring raw text against a fixed allowance does not work: JSON quotes every
 * line, `summary` runs to 890 chars in the store, and the envelope varies per
 * thread. `thread` reserved a flat 1,200 and assembled a 16,665-byte row against
 * a 16,384 cap — whereupon cap(, ctx) dropped the only row it had and the caller got
 * an empty answer advising them to narrow a question that was already one
 * thread. Budget against the real envelope and the row always fits.
 */
const TURN_NOTE_SAMPLE = "999 of 999 of the owner's turns shown — ask about a narrower part";

function fitInto(row, field, items, notePlaceholder) {
  const envelope = JSON.stringify({ ...row, [field]: [], note: notePlaceholder }).length;
  const budget = MAX_BYTES - envelope;
  const kept = [];
  let used = 0;
  for (const item of items) {
    const cost = JSON.stringify(item).length + 1; // its quoting, and the comma after it
    if (used + cost > budget) break;
    kept.push(item);
    used += cost;
  }
  return kept;
}

/**
 * The one pile that is not here. Letterboxd's watchlist is not in the corpus —
 * only ratings and reviews were ever exported — and t0_tv is watch history, not
 * a queue. Every backlog answer carries this, because an assistant that sees
 * read/resume/make/buy and no watch will otherwise conclude nothing is
 * queued to watch, which is the opposite of true.
 */
/**
 * The release pool is taste-blind by construction, and saying so is not a
 * disclaimer. It is a crawl of a handful of scene tags chosen by the instance,
 * so a record outside those scenes was never looked at — its absence is a fact
 * about the crawl and says nothing about whether the owner would like it. Every
 * answer carries this for the same reason WATCH_GAP is carried: a coverage gap
 * the caller cannot see from the rows is one they will read as a judgement.
 *
 * How MANY scenes is deliberately not stated. Which ones are crawled is an
 * instance fact (ADR-0014) and the engine does not get to know it; the answer
 * carries the scenes it actually matched, which is the part a caller can use.
 */
const POOL_GAP =
  "this pool is a crawl of seven Bandcamp label rosters, not a survey of everything released \u2014 a record absent from it was not judged and not rejected. It reaches music that has a publisher and structurally cannot reach music that publishes itself: the rage and digicore end, which is the larger half of the listening record, is not on Bandcamp as label rosters at all. Ask `criticism` for that half";

const WATCH_GAP =
  "watching is not covered: the Letterboxd watchlist was never exported, so absence of films here is a gap in the data, not an empty queue";

/**
 * The other half of the television record, and why only one half can be
 * measured.
 *
 * Trakt records episodes watched and nothing about how many there were, so
 * "did he finish it" is not a hard question over t0_tv, it is an unanswerable
 * one. MAL carries a total per entry, which is what makes a fraction possible —
 * and MAL only covers anime. Every answer that reports on progress says so,
 * because a reader who sees 40 anime measured and no drama measured will read
 * the silence as "he finishes everything else".
 */
const COUNT_GAP =
  "only the anime shelf carries episode totals \u2014 the rest of the television record is Trakt, which counts what was watched and never how much there was to watch, so no other show here can be called finished or unfinished";

/**
 * What a beer check-in IS, beyond its name.
 *
 * The Untappd export carries all of this and the loader has kept all of it since
 * the zone was written; the surface returned the name and the score and nothing
 * else, so the top of the scale read as a list of product names. A reader can
 * guess New Zealand hops off "TDH All NZ Everything" — and a guess off a product
 * name is not a finding, which is exactly the shape of answer this omission
 * produced. The style is the field that makes the question answerable at all.
 *
 * `abv` is CAST because the column is TEXT off a CSV, like every other number in
 * this store; the rest are names and stay text.
 */
const BEER_META = [
  ["brewery", "brewery_name"],
  ["style", "beer_type"],
  ["abv", "CAST(nullif(beer_abv,'') AS REAL)"],
  ["venue", "venue_name"],
  ["venue_city", "venue_city"],
  ["serving", "serving_type"],
];

/** `, expr AS key` for each pair, or nothing — so a tool with no metadata is unchanged. */
const selectMeta = (meta) =>
  meta ? meta.map(([k, expr]) => `, ${expr} AS ${k}`).join("") : "";

/**
 * Drop the empty ones rather than returning "".
 *
 * The RSS feed carries a title, a comment, a timestamp and a link — the export
 * columns are export-only, so every check-in newer than the last CSV export has
 * a blank style and a blank brewery. An empty string in a `style` key reads as
 * "this beer has no style"; an absent key reads as "this row does not say",
 * which is the true one.
 */
function withMeta(row, meta) {
  if (!meta) return row;
  const out = { ...row };
  for (const [k] of meta) {
    if (out[k] === null || out[k] === undefined || out[k] === "") delete out[k];
  }
  return out;
}

/**
 * The dining problem, on the other scale.
 *
 * `taste_summary(kind:'dining')` exists because a median of 8.1 makes an 8 look
 * like praise. Beer averages 3.78 of 5 and had no equivalent, so a 4.0 read as
 * mild approval when it may sit near the top of the distribution — and
 * `taste_profile`'s `outing.breweryMinRating` is literally 4.0, a threshold
 * nobody could interpret without the distribution behind it.
 */
const BEER_CALIBRATION_POINTER =
  "the 0-5 beer scale is not read off its face \u2014 call taste_summary(kind:'beer') for the median and the deciles before calling any of these numbers high";

const BEER_META_GAP =
  "brewery, style, abv, venue and serving come from the CSV export only \u2014 a check-in pulled from the RSS feed since the last export carries the name and the score alone, and those keys are absent rather than empty";

/**
 * The beer scale, calibrated from the beer log.
 *
 * `taste_summary(kind:'dining')` is a document taste-engine writes and this
 * surface mirrors. There is no beer equivalent and nothing upstream is going to
 * write one — taste-engine has never seen the check-in log — so this is
 * computed, from the distribution it is a statement about.
 *
 * The whole histogram comes back in one query and everything else is arithmetic
 * here. Untappd rates in quarter steps, so a 0-5 scale has twenty populated
 * buckets at most: cheap to fetch whole, and exact, where a SQL percentile would
 * have to be approximated or leaned on a window function D1's SQLite may or may
 * not have compiled in.
 *
 * Returns null when nothing is rated, which is a served-but-empty zone rather
 * than an error.
 */
async function beerCalibration(env) {
  const score = "nullif(CAST(nullif(rating_score,'') AS REAL), 0)";
  const hist = await q(
    env,
    `SELECT ${score} AS v, count(*) AS n
     FROM t0_beer WHERE ${score} IS NOT NULL
     GROUP BY v ORDER BY v`
  );
  if (!hist.length) return null;

  const [totals] = await q(
    env,
    `SELECT count(*) AS checkins,
            sum(CASE WHEN ${score} IS NULL THEN 1 ELSE 0 END) AS unrated,
            max(substr(created,1,10)) AS last
     FROM t0_beer`
  );

  const rated = hist.reduce((a, r) => a + r.n, 0);
  const mean = hist.reduce((a, r) => a + r.v * r.n, 0) / rated;

  // The value at or below which p of the ratings fall. Walks the cumulative
  // counts, so it is the real order statistic and not an interpolation between
  // buckets a quarter-step apart.
  const at = (p) => {
    const target = p * rated;
    let seen = 0;
    for (const r of hist) {
      seen += r.n;
      if (seen >= target) return r.v;
    }
    return hist[hist.length - 1].v;
  };
  const median = at(0.5);
  const deciles = Array.from({ length: 9 }, (_, i) => at((i + 1) / 10));

  // Where a 4.0 actually sits. This is the number the reader came for: the
  // threshold in taste_profile is 4.0, and nobody can read it without knowing
  // what share of the record clears it.
  const shareAtOrAbove = (v) =>
    hist.filter((r) => r.v >= v).reduce((a, r) => a + r.n, 0) / rated;
  const pct = (x) => `${(x * 100).toFixed(0)}%`;
  const num = (x) => (Math.round(x * 100) / 100).toFixed(2).replace(/\.?0+$/, "");
  // Thousands separators without Intl. The runtime has it, but a document whose
  // digits depend on which ICU build the isolate was compiled with is a document
  // that reads differently in test and in production for no reason.
  const n = (x) => String(x ?? 0).replace(/\B(?=(\d{3})+(?!\d))/g, ",");

  const text = [
    "# The beer scale, calibrated",
    "",
    `Computed from the check-in log itself rather than written by hand: ${n(rated)} rated`,
    `check-ins out of ${n(totals?.checkins ?? rated)}, last logged ${totals?.last ?? "unknown"}.`,
    "",
    "## Read this before reading a number",
    "",
    `The scale runs 0-5. The mean is ${num(mean)} — the number every other tool on this`,
    `surface hands back — and the median is ${num(median)}. ${pct(shareAtOrAbove(4))} of rated check-ins`,
    `are at 4.0 or above, ${pct(shareAtOrAbove(4.5))} are at 4.5 or above, and the ninetieth`,
    `percentile is ${num(at(0.9))}.`,
    "",
    `A 4.0 therefore sits above ${pct(1 - shareAtOrAbove(4))} of what they drank and level with or`,
    "below the rest. That is the fact to carry into a sentence about it, and it is",
    "not the fact that 4 out of 5 suggests on its face.",
    "",
    "`taste_profile` carries `outing.breweryMinRating`, a threshold stated on this",
    "same scale. Read it against the table below before treating it as a bar for a",
    "favourite: on this distribution a threshold at 4.0 admits",
    `${pct(shareAtOrAbove(4))} of what they drink.`,
    "",
    "## Deciles",
    "",
    "| decile | at or below |",
    "|---|---|",
    ...deciles.map((v, i) => `| ${(i + 1) * 10}% | ${num(v)} |`),
    "",
    "## Every step that occurs",
    "",
    "Untappd rates in quarter steps, so these are the buckets the record actually",
    "uses rather than a binning chosen here.",
    "",
    "| rating | check-ins | share |",
    "|---|---|---|",
    ...hist.map((r) => `| ${num(r.v)} | ${n(r.n)} | ${pct(r.n / rated)} |`),
    "",
    "## What this scale does not carry",
    "",
    ...(totals?.unrated
      ? [`${n(totals.unrated)} check-ins carry no rating at all. They are absent from every`,
         "number above, and they are not zeroes.",
         ""]
      : []),
    "Rating happens at the point of drinking, so this is a judgement on nearly",
    "everything consumed rather than on a selected few — which is the opposite of",
    "the music record, where the play count is the only judgement there is.",
  ].join("\n");

  return { kind: "beer", text };
}

const q = (env, sql, ...binds) =>
  env.DB.prepare(sql).bind(...binds).all().then((r) => r.results ?? []);

// The scrobble stream's aggregates, read off its per-day rollup instead of the
// stream (engine publish_cf.py, `_emit_music_day`). Every statement here used to
// scan all ~44k rows of t0_music; on 2026-11-24 those scans alone spent over a
// million of D1's five-million-row daily budget and took the nightly down with
// them. `t0_music_day` holds one row per day — `plays`, and `artists` as a JSON
// array of [artist, plays] — so a total reads ~1,100 rows and a window reads only
// its own days (`day` is indexed). json_each unpacks a day without being billed
// as rows read. The answers are the old ones exactly: `day` IS
// substr(created,1,10), the expression those scans filtered on, and
// tests/test_music_day.py runs both against the same stream to hold that.
//
// The tools that use these still declare `reads: t0_music`. The rollup is not a
// zone; it is the stream counted, and its exposure is the stream's (ADR-0019).
// DERIVED_FROM says so in one place, and the reads-match-the-SQL check in
// test/run.mjs reads it: a query on the rollup must declare the stream.
export const DERIVED_FROM = { t0_music_day: "t0_music" };
const MUSIC_TOTAL =
  "SELECT COALESCE(sum(plays), 0) AS n, max(day) AS last_logged FROM t0_music_day";
const MUSIC_WINDOW_ARTISTS = `
  SELECT json_extract(j.value, '$[0]') AS artist, sum(json_extract(j.value, '$[1]')) AS plays
  FROM t0_music_day d, json_each(d.artists) j
  WHERE d.day BETWEEN ? AND ?
  GROUP BY 1`;

/**
 * The full text of ONE row, found by meaning rather than by id.
 *
 * `read_note` and `read_post` were the same forty lines twice — semantic lookup,
 * miss guard, fetch, clip against a hand-rolled byte budget, explain the clip.
 * They were also the only two places in this file that budgeted bytes by hand
 * instead of going through cap(, ctx), which is exactly the shape a second copy
 * takes when the first one is copied.
 *
 * Semantic lookup is load-bearing, not incidental (ADR-0007): there is no id to
 * pass and no cursor to walk, so one named thing per call is the hardest shape
 * to bulk-extract with. That property lives here now, in one place, rather than
 * being restated wherever someone needs a whole document.
 */
// A note that does not ground (ADR-0036): a Mixed page, or one with [!claude]
// blocks. It is listed and findable, but its body is not the owner's words.
// The vector sidecar marks such a hit, and its atoms, `note_grounds: false`.
// Everywhere a tool would quote a note body AS the owner's, such a note is
// either labelled with this or left out; its atoms are verified spans of his
// and stay quotable.
export const NOT_HIS = "mixed: this note holds Claude's words beside the owner's, unverified as theirs — never quote it as the owner's";
const notHis = (h) => h?.note_grounds === false;

async function readOne(env, { topic, kind, table, key, select, missing, onClip }) {
  const [hit] = await search(env, topic, { k: 1, kind });
  if (!hit) return { rows: [], note: `no ${missing} matched` };

  const rows = await q(env, `SELECT ${select} FROM ${table} WHERE ${key} = ? LIMIT 1`, hit.ref);
  if (!rows.length) return { rows: [], note: `matched a ${missing} that is not published` };

  const row = rows[0];
  const full = row.body ?? "";
  // Budget against the real envelope, not a guessed constant: the metadata
  // around the body differs per table, and a flat allowance is how a single
  // row ends up over the cap and gets dropped entirely.
  const envelope = JSON.stringify({ ...row, body: "", match_score: 0.999, note: "" }).length;
  const budget = MAX_BYTES - envelope - 200;
  const clipped = full.length > budget;

  const mixed = notHis(hit);
  const notes = [clipped ? onClip(row, budget, full.length) : null, mixed ? NOT_HIS : null].filter(Boolean);
  return {
    rows: [{ ...row, match_score: hit.score, ...(mixed ? { voice: "mixed" } : {}),
             body: clipped ? full.slice(0, budget) : full }],
    ...(notes.length ? { note: notes.join("; ") } : {}),
  };
}

/**
 * Three orthogonal facets on every tool (ADR-0015). They are not decoration:
 * `class` is what would make an answer a lie, `domain` is what the rows are
 * about, `kind` is what one row is. The README table is generated from them and
 * test/run.mjs fails on an unknown value, so a new tool cannot ship unclassified.
 *
 * `class` — the act that produced the row, which is what a caller gets wrong.
 *   revealed    they did it; no intent was stated (plays, ratings, commits)
 *   authored    their words, deliberately written
 *   intent      declared want, not consummated — and nobody prunes these
 *   possession  they paid for it and kept it
 *   dialogue    co-authored; half of it is another model and is not them
 *   derived     a machine concluded it (T2) — never quote it as theirs
 *   world       not about them at all; a candidate pool
 *   lens        owns no rows; joins across the classes above
 *
 * `domain` — what the rows are about. "*" means the caller chooses: the tool
 * takes the domain as an argument rather than being fixed to one. class:lens
 * implies domain:"*"; the reverse does not hold.
 *
 * `kind` — the shape of one row, which predicts the failure mode. A judgement
 * is unreadable without its scale, a pointer goes stale silently, a vector is
 * never quotable, and an event is the only kind that cannot lie about recency.
 */
export const CLASSES = ["revealed", "authored", "intent", "possession", "dialogue", "derived", "world", "lens"];
export const DOMAINS = ["culture", "table", "mind", "workshop", "commitments", "world", "*"];
export const KINDS = ["event", "judgement", "text", "entity", "pointer", "vector", "mixed"];

// The director, off the same Letterboxd page as the community average. Filled
// in over a few nights, so an absent key means "not fetched yet", not "none".
const FILM_META = [["director", "director"]];

const RATINGS_SRC = {
    // `status` is 'watched' or 'dropped' (started, not finished: the owner's
    // Letterboxd didn't-finish list, ADR-0043). A lookup returns it, so "have I
    // seen X?" can say "you started it and stopped" instead of "not in the record".
    films:       { table: "t0_film",   label: "title",      col: "rating",       scale: "0-5", url: "origin_ref", status: "status", extra: FILM_META },
    books:       { table: "t0_book",   label: "title",      col: "my_rating",    scale: "0-5", status: "shelf", where: "AND shelf IN ('read','partly-read')" },
    beer:        { table: "t0_beer",   label: "beer_name",  col: "rating_score", scale: "0-5", extra: BEER_META },
    restaurants: { table: "t1_visits", label: "restaurant", col: "rating",       scale: "0-10" },
    // Television's only ratings. Trakt has none, so before the MAL list
    // landed the honest answer for the whole medium was "he does not rate
    // it" \u2014 true of Trakt and false of him. MAL's 0 means unrated
    // rather than terrible, which the shared `> 0` filter already reads
    // correctly.
    anime:       { table: "t0_anime",  label: "title",      col: "score",        scale: "1-10", url: "url" },
};

/**
 * `ratings(title:)` — "have I seen X?" as one bounded question.
 *
 * The ranked answer is the top twenty, so a title missing from it says nothing,
 * and assistants kept reading that silence as "not seen" and recommending
 * things already watched. A lookup is the opposite shape: one named thing per
 * call, which ADR-0007 already treats as the hardest shape to bulk-extract
 * with. It drops the rating filter (a film logged without stars was still
 * seen) and, for books, every shelf, returning the shelf so 'to-read' is not
 * mistaken for read.
 */
async function ratingsLookup(env, { medium, title, director }, ctx) {
  // A director is a film fact, so it narrows to films whatever medium was asked.
  if (director) medium = "films";
  const picked = medium ? { [medium]: RATINGS_SRC[medium] } : RATINGS_SRC;
  const term = director ?? title;
  const field = director ? "director" : null;
  const needle = clipLike(`%${term.toLowerCase().replace(/[\\%_]/g, (c) => "\\" + c)}%`);
  const out = [];
  for (const [name, d] of Object.entries(picked)) {
    if (!d) continue;
    const urlCol = d.url ? `${d.url} AS url,` : "";
    const statusCol = d.status ? `${d.status} AS status,` : "";
    const rows = await q(
      env,
      `SELECT ${d.label} AS label, CAST(${d.col} AS REAL) AS rating, ${urlCol} ${statusCol}
              substr(created,1,10) AS when_${selectMeta(d.extra)}
       FROM ${d.table}
       WHERE lower(COALESCE(${field ?? d.label}, '')) LIKE ? ESCAPE '\\'
       ORDER BY created DESC, id
       LIMIT ?`,
      needle, probe(ctx)
    );
    for (const r of rows) {
      const row = { medium: name, scale: d.scale, ...withMeta(r, d.extra) };
      // 0 and NULL both mean "logged, not rated", never "rated zero".
      if (!(row.rating > 0)) row.rating = null;
      out.push(row);
    }
  }
  const capped = cap(out, ctx);
  const where = medium ? medium : "any rated medium (films, books, beer, restaurants, anime)";
  const what = director ? `director '${director}'` : `title '${title}'`;
  const note = capped.rows.length
    ? `lookup for ${what} in ${where}; rating null = logged without a rating`
      + (out.some((r) => r.medium === "films" && r.status === "dropped")
        ? "; a film with status 'dropped' was started and NOT finished (their didn't-finish list): treat it as tried and abandoned, not as unseen, and do not recommend it back"
        : "")
    : director
      ? `no logged film directed by anyone matching '${director}'. Directors are filled in over a few nights after a film is logged, so a very recent watch may not carry one yet.`
      : `no title matching '${title}' in ${where}. Not in the record, which is good evidence but not proof: TV outside anime is in \`watching\`, and anything never logged is invisible here.`;
  return { ...capped, order: "recent", note: [capped.note, note].filter(Boolean).join(" \u00b7 ") };
}

/**
 * `ratings(dropped:true)` — the films the owner started and did not finish
 * (ADR-0043). The list carries no date and no rating, so the order is the
 * title's and each row says only what was abandoned. A film also logged as
 * watched is not here: watched wins.
 */
async function droppedFilms(env, ctx) {
  const rows = await q(
    env,
    `SELECT title AS label, year, CAST(rating AS REAL) AS rating, origin_ref AS url,
            substr(created,1,10) AS when_${selectMeta(FILM_META)}
     FROM t0_film WHERE status = 'dropped'
     ORDER BY lower(title), id
     LIMIT ?`,
    probe(ctx)
  );
  const out = rows.map((r) => {
    const row = { medium: "films", status: "dropped", ...withMeta(r, FILM_META) };
    if (!(row.rating > 0)) row.rating = null;
    return row;
  });
  const capped = cap(out, ctx);
  const note = capped.rows.length
    ? "films started and not finished, from their Letterboxd didn't-finish list; undated and unrated (a film also logged as watched counts as watched, not here). A drop is a signal about the film, not a verdict: it can mean bad timing as easily as dislike"
    : "no dropped films in the record";
  return { ...capped, order: "title", note: [capped.note, note].filter(Boolean).join(" \u00b7 ") };
}

// An attention thread's `Chats` cell, one claude.ai chat per line as
// `<chat uuid> <title>`, as links. A line without a uuid is skipped rather than
// guessed at: a wrong link is worse than a missing one.
const CHAT_LINE = /^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\s*(.*)$/i;
export function chatLinks(cell) {
  return String(cell ?? "").split("\n").map((l) => l.trim().match(CHAT_LINE)).filter(Boolean)
    .map(([, id, title]) => ({ title: title.replace(/^\((.*)\)$/, "$1").trim() || null,
                               url: `https://claude.ai/chat/${id.toLowerCase()}` }));
}

// D1 refuses a LIKE pattern over 50 bytes ("LIKE or GLOB pattern too
// complex"), and every tool here builds one straight from what the caller
// typed, so a long topic failed the whole call (saves, 2026-11-26, a 63-char
// comma list). Clipped to the first 48 bytes instead: the match widens a
// little — anything containing the opening of the phrase — rather than erroring.
const LIKE_MAX_BYTES = 50;
const ENC = new TextEncoder();
export function clipLike(pattern) {
  if (ENC.encode(pattern).length <= LIKE_MAX_BYTES) return pattern;
  let body = pattern.slice(1, -1);
  while (body && ENC.encode(`%${body}%`).length > LIKE_MAX_BYTES) body = body.slice(0, -1);
  if (body.endsWith("\\")) body = body.slice(0, -1); // never end on a dangling escape
  return `%${body}%`;
}
export function likeOf(s) {
  return s == null ? null : clipLike(`%${String(s).toLowerCase()}%`);
}

// Saves search, measured on the 2,480-save library against 18 queries the audit
// log recorded coming back empty (2026-11-25; numbers in the PR).
//
// The prefix is BGE's own instruction for short-query-to-passage retrieval,
// applied to the query only — the corpus is embedded without it, as BGE
// intends. It ranked the right save higher on short queries ("fragrance
// perfume" -> the owner's signature-scent save; "homeless" -> a tiny-home
// village) and lowers every score, so the floor below is set WITH it.
//
// The floor is set on LIVE scores, not local ones. The corpus is embedded by
// fastembed in CI and the query by Workers AI, and the two copies of the model
// disagree by ~0.08: tuned locally at 0.63, it called "fragrance perfume" weak
// live (0.60) while returning exactly the right saves. Live, right answers
// topped at 0.60-0.76 (fragrance, meaning, meditation, AI art ethics) and empty
// or loose topics at 0.47-0.58 (lolcow, Karlsson, malleable software, emotional
// labor, relationship anarchy). It cannot catch everything — "mental load"
// scores 0.63 on essays about compression — which is why `exact` is reported
// and the description tells the reader to say when nothing contains their words.
export const SAVES_QUERY_PREFIX = "Represent this sentence for searching relevant passages: ";
export const SAVES_WEAK_BELOW = 0.59;

/**
 * `against` (ADR-0033): which of the owner's own rows might cut against a claim.
 *
 * Phase 1 stores nothing. It takes what `whats_relevant` already retrieves for
 * the claim and re-ranks it on cheap, deterministic cues in the text: revision
 * words, corrections, contrast, open questions, and when a row was written
 * relative to the other matches. The cues fire on wording, not on stance — a
 * "but" is not a disagreement — so every row says which cue fired (`why`) and
 * the calling agent decides whether it actually disagrees (ADR-0013 §2).
 *
 * Weights are ordinal, not calibrated: a revision ("I was wrong", "no longer")
 * outranks a correction ("actually"), which outranks an open question, which
 * outranks a bare contrast word. A cue in a sentence that shares words with the
 * claim counts in full; one elsewhere in a long note counts for half, because a
 * "but" three pages from the topic says nothing about it.
 */
export const AGAINST_CUES = [
  { cue: "revision", weight: 3,
    re: /\b(i was wrong|i'?m wrong|i was mistaken|changed my mind|change my mind|no longer|used to (?:think|believe|feel|say)|not any ?more|on reflection|in hindsight|i take (?:it|that) back|i now think|now i think|i don'?t think that'?s right|rethink|reconsider(?:ed)?|walk(?:ed)? (?:it|that) back)\b/i },
  { cue: "correction", weight: 2,
    re: /\b(actually|in fact|turns out|it turned out|the opposite|the reverse|counter-?example|objection|i disagree|disagree|push ?back)\b/i },
  { cue: "open question", weight: 1.5,
    re: /\?|\b(not sure|unsure|unclear|i wonder|open question|i don'?t know|doubt(?:ful)?)\b/i },
  { cue: "contrast", weight: 1,
    re: /\b(but|however|although|though|on the other hand|whereas|yet|unless|except)\b/i },
];
// Days a row must postdate the earliest match before "written later" is said.
const AGAINST_LATER_DAYS = 30;
// How many hits to re-rank. A pool, not a page: D1 binds at most 100 values,
// and the claim and the counter-phrasing share them.
const AGAINST_POOL = 48;
const AGAINST_COUNTER_POOL = 24;
const AGAINST_EXCERPT = 420;
const STOP = new Set(("that this with from have what about when they them their there "
  + "which would could should into than then just more most some only also been being "
  + "were will your does doesn make made like even much many very over such").split(" "));

export function contentWords(s) {
  return new Set(String(s ?? "").toLowerCase().match(/[a-z][a-z'-]{3,}/g)?.filter((w) => !STOP.has(w)) ?? []);
}

/** Sentences, verbatim, with their offsets — an excerpt must be the owner's words exactly. */
function sentences(text) {
  const out = [];
  const re = /[^.!?\n]+(?:[.!?]+|\n|$)/g;
  let m;
  while ((m = re.exec(text)) !== null) {
    if (m[0].trim()) out.push({ s: m[0], at: m.index });
    if (m[0] === "") re.lastIndex++;
  }
  return out;
}

/**
 * The text with every `>`-quoted line blanked. Those lines are someone else's
 * words — a pasted quote, a model's reply, a register's wording of a claim
 * (exo-me ADR-0025) — and the atom cutter labels them `quoted`, never the
 * owner's voice. A cue on such a line is not the owner pushing back, and an
 * excerpt labelled `authored` must not reach into one. Line count is kept, so
 * paragraphs stay apart.
 */
export function plainLines(text) {
  return String(text ?? "").split("\n").map((l) => (l.trimStart().startsWith(">") ? "" : l)).join("\n");
}

/**
 * Lines a note carries that hold nothing of the owner's to quote, blanked: what
 * `plainLines` blanks, front matter, and header lines a page or a digest adds
 * ("Chat date: …", "Belief · Open question · confidence …"). An excerpt chosen
 * from what is left is still verbatim; only blank lines differ.
 */
const META_LINE = /^(?:chat date|date|created|updated|tags?|status|type|kind|source|confidence|authorship)\s*:/i;
export function quotableLines(text) {
  const lines = plainLines(text).split("\n");
  // Front matter only when it closes, near the top: a lone `---` is a rule.
  const close = lines[0]?.trim() === "---" ? lines.slice(1, 40).findIndex((l) => l.trim() === "---") + 1 : 0;
  return lines.map((l, i) => {
    if (i <= close && close > 0) return "";
    const t = l.trim();
    return META_LINE.test(t) || (t.match(/ · /g) ?? []).length >= 2 ? "" : l;
  }).join("\n");
}

/**
 * Whether a span (an atom) is worth quoting as an excerpt: none of it is a
 * quoted or header line, and it is not a bare heading, a pasted-content
 * placeholder, an image or a link, or under two content words. Short, vague
 * lines score high against almost any query in this embedding space, so they
 * have to be ruled out by shape, not by score.
 */
export function quotableSpan(text) {
  const t = String(text ?? "").trim();
  if (!t || quotableLines(t).trim() !== t) return false;
  if (!t.includes("\n") && /^#{1,6}\s/.test(t)) return false;
  if (/^\[pasted:/i.test(t) || /^!\[/.test(t) || /^<?https?:\/\/\S+>?$/.test(t)) return false;
  return contentWords(t).size >= 2;
}

/**
 * The excerpt for one note, from its scored spans `[{ text, score }]`: among the
 * quotable spans within SPAN_MARGIN of the best one, the span sharing most words
 * with the idea, then the closest. Null when none is quotable.
 */
const SPAN_MARGIN = 0.08;
// D1 binds at most 100 values: the span texts are fetched in one IN list.
const SPAN_BINDS = 96;
export function pickSpan(spans, words) {
  const ok = (spans ?? []).filter((x) => quotableSpan(x.text));
  if (!ok.length) return null;
  const top = Math.max(...ok.map((x) => x.score ?? 0));
  return ok.filter((x) => (x.score ?? 0) >= top - SPAN_MARGIN)
    .map((x) => ({ ...x, n: overlap(words, x.text) }))
    .sort((a, b) => b.n - a.n || (b.score ?? 0) - (a.score ?? 0))[0];
}

const stemOf = (w) => (w.length >= 6 ? w.slice(0, 6) : w);

/**
 * The cues in one text, against the claim's words. Returns the best sentence's
 * cues, the total weight, and a verbatim excerpt around it (null if no cue).
 * Only the owner's lines count: `>`-quoted lines are blanked first.
 * `nearOnly` counts only sentences that name the claim's words (`context_for`):
 * a "?" or an "actually" elsewhere in the note is not about this idea. `stem`
 * matches words by their first six letters, so "relationship" meets
 * "relationships".
 */
export function againstCues(text, claimWords = new Set(), { nearOnly = false, stem = false } = {}) {
  const body = plainLines(text);
  const claimStems = new Set([...claimWords].map(stemOf));
  let best = null;
  for (const { s, at } of sentences(body)) {
    const hit = AGAINST_CUES.map((c) => ({ c, m: s.match(c.re) })).filter((x) => x.m);
    if (!hit.length) continue;
    const words = contentWords(s);
    const near = stem ? [...words].some((w) => claimStems.has(stemOf(w))) : [...claimWords].some((w) => words.has(w));
    if (nearOnly && !near) continue;
    const weight = hit.reduce((a, { c }) => a + c.weight, 0) * (near ? 1 : 0.5);
    if (!best || weight > best.weight) {
      // A "sentence" can be a whole unpunctuated page; then centre on the cue.
      const cueAt = at + Math.min(...hit.map(({ m }) => m.index));
      const [sAt, sLen] = s.length > AGAINST_EXCERPT
        ? [cueAt, 0] : [at, s.length];
      best = { weight, at: sAt, len: sLen, near, sentence: s,
               cues: hit.map(({ c, m }) => ({ cue: c.cue, match: m[0].trim() || m[0] })) };
    }
  }
  if (!best) return { weight: 0, cues: [], excerpt: null, sentence: null };
  // Centre the excerpt on the sentence, then widen to whole-ish context.
  const pad = Math.max(0, Math.floor((AGAINST_EXCERPT - best.len) / 2));
  const from = Math.max(0, best.at - pad);
  const to = Math.min(body.length, best.at + best.len + pad);
  const excerpt = (from > 0 ? "…" : "") + body.slice(from, to).trim() + (to < body.length ? "…" : "");
  return { weight: best.weight, cues: best.cues, near: best.near, excerpt, sentence: best.sentence };
}

// The same sentence, copied into several notes, is one piece of pushback, not
// several. Compared on letters and digits only, so case, punctuation and
// spacing differences between copies do not split them. Too short a sentence
// ("But why?") is left alone: two notes asking it are not one note.
const AGAINST_SAME_MIN = 30;
const AGAINST_ALSO_IN = 3;
export function sentenceKey(s) {
  const k = String(s ?? "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  return k.length >= AGAINST_SAME_MIN ? k : null;
}

/**
 * Rank candidates: each `{ key, kind, text, date, similarity, ... }`.
 * Only rows with a text cue qualify — timing alone is not a reason to call a
 * row a counterpoint, and padding with agreeing rows is the failure this tool
 * exists to avoid. Timing adds weight and a `why` line. One row per source.
 */
export function rankAgainst(candidates, claim, { posts = [], nearOnly = false } = {}) {
  const words = contentWords(claim);
  const dated = candidates.map((c) => c.date).filter(Boolean).sort();
  const earliest = dated[0] ?? null;
  const dayOf = (d) => Date.parse(`${String(d).slice(0, 10)}T00:00:00Z`);
  const out = [];
  for (const c of candidates) {
    const plain = plainLines(c.text);
    if (!plain.trim()) continue;          // nothing of the owner's to excerpt
    const t = againstCues(plain, words, { nearOnly, stem: nearOnly });
    let replaces = c.replaces?.length ? c.replaces : null;
    // He linked this as replacing an earlier view: a revision he made
    // explicit, which no wording cue has to find. Near when the claim's words
    // are in this row's title or text, or in the title of what it replaced.
    const named = replaces && contentWords([c.title, ...replaces.map((x) => x.title)].join(" "));
    const near = replaces && ([...words].some((x) => named.has(x)) || [...words].some((x) => contentWords(plain).has(x)));
    if (nearOnly && !near) replaces = null;
    if (!t.cues.length && !replaces) continue;
    const why = t.cues.map((x) => `${x.cue}: "${x.match}"${t.near ? "" : " (not in a sentence naming the claim's words)"}`);
    let weight = t.weight;
    if (replaces) {
      weight += AGAINST_CUES[0].weight * (near ? 1 : 0.5);
      why.unshift(...replaces.map((x) => `revision: replaces an earlier view he linked as superseded, "${x.title ?? "untitled"}"${near ? "" : " (the claim's words are not in either)"}`));
    }
    if (c.date && earliest && (dayOf(c.date) - dayOf(earliest)) / 864e5 >= AGAINST_LATER_DAYS) {
      weight += 0.75;
      why.push(`later: written ${c.date.slice(0, 10)}, after a match from ${earliest.slice(0, 10)} on this topic`);
    }
    if (c.kind !== "post" && c.date) {
      const before = posts.filter((p) => p.date && p.date < c.date && p.key !== c.key);
      if (before.length) {
        weight += 1;
        why.push(`after publishing: written after the published post "${before[0].title}" (${before[0].date.slice(0, 10)})`);
      }
    }
    out.push({ ...c, excerpt: t.excerpt ?? bestPassage(plain.replace(/\n{3,}/g, "\n\n"), words, AGAINST_EXCERPT), sentence: t.sentence, why,
               rank: Math.round((weight + 4 * (c.similarity ?? 0)) * 1000) / 1000 });
  }
  out.sort((a, b) => b.rank - a.rank || (b.similarity ?? 0) - (a.similarity ?? 0));
  const seen = new Set();
  const byKey = out.filter((r) => (seen.has(r.key) ? false : (seen.add(r.key), true)));
  // One row per cue sentence: the best-ranked copy stays, and the other notes
  // holding the same sentence are named on it (`also_in`), so nothing is hidden
  // and the slots go to different pushback.
  const kept = new Map();
  const rows = [];
  for (const r of byKey) {
    const k = sentenceKey(r.sentence);
    const first = k && kept.get(k);
    if (first) {
      if ((first.also_in ??= []).length < AGAINST_ALSO_IN)
        first.also_in.push({ title: r.title ?? null, date: r.date ?? null,
          ...(r.notion_id ? { notion_id: r.notion_id } : {}),
          ...(r.link ? { link: r.link } : {}), ...(r.url ? { url: r.url } : {}) });
      continue;
    }
    if (k) kept.set(k, r);
    rows.push(r);
  }
  return rows;
}

// D1 binds at most 100 values; two per id.
const SUPERSEDE_IDS = 48;
const SUPERSEDE_FOLLOW = 10;
const nodeOf = (x) => String(x ?? "").replace(/-/g, "").toLowerCase();

/**
 * Supersedes links among the retrieved notes, from `t1_link`: a Notion
 * relation named Supersedes or Superseded by (exo-me ADR-0025), or a
 * `supersedes` edge. Each candidate that replaces an earlier view gets
 * `replaces`; a retrieved view that has been replaced brings in the note that
 * replaced it, when that note grounds. Mutates `candidates`; returns how many
 * notes it added. Absent `t1_link`, it does nothing.
 */
async function followSupersedes(env, hits, notes, candidates) {
  const has = await q(env, "SELECT name FROM sqlite_master WHERE type='table' AND name = 't1_link'");
  if (!has.length) return 0;
  // Every note the search found, grounding or not: a replaced view does not
  // ground, and it is exactly the one whose successor we want.
  const score = new Map();   // node -> { score, via }
  for (const h of hits) {
    const id = h.kind === "note" ? (notes.get(h.ref)?.notion_id || h.notion_id)
      : h.kind === "atom" ? h.notion_id : null;
    const n = nodeOf(id);
    if (n && !(score.get(n)?.score >= h.score)) score.set(n, { score: h.score, via: h.via });
  }
  for (const c of candidates) {
    const n = nodeOf(c.notion_id);
    if (n && !score.has(n)) score.set(n, { score: c.similarity ?? 0, via: c.via });
  }
  const ids = [...score.entries()].sort((a, b) => b[1].score - a[1].score).slice(0, SUPERSEDE_IDS).map(([n]) => n);
  if (!ids.length) return 0;
  const ph = ids.map(() => "?").join(",");
  const edges = await q(env,
    `SELECT src, dst, edge_type, via, src_label, dst_label FROM t1_link
     WHERE ((edge_type = 'relation' AND lower(via) IN ('supersedes', 'superseded by')) OR edge_type = 'supersedes')
       AND (src IN (${ph}) OR dst IN (${ph}))
     ORDER BY src, dst LIMIT 400`, ...ids, ...ids);
  // newer -> [{ older, title }], and older -> newer, both directions of one link.
  const replaces = new Map();
  const replacedBy = new Map();
  const label = new Map();
  for (const e of edges) {
    const back = String(e.via ?? "").toLowerCase() === "superseded by";
    const [newer, older] = back ? [nodeOf(e.dst), nodeOf(e.src)] : [nodeOf(e.src), nodeOf(e.dst)];
    label.set(newer, back ? e.dst_label : e.src_label);
    label.set(older, back ? e.src_label : e.dst_label);
    const list = replaces.get(newer) ?? [];
    if (!list.some((x) => x.notion_id === older)) list.push({ notion_id: older, title: label.get(older) || null });
    replaces.set(newer, list);
    if (!replacedBy.has(older)) replacedBy.set(older, new Set());
    replacedBy.get(older).add(newer);
  }
  if (!replaces.size) return 0;
  const have = new Set(candidates.map((c) => nodeOf(c.notion_id)).filter(Boolean));
  for (const c of candidates) {
    const r = replaces.get(nodeOf(c.notion_id));
    if (r) c.replaces = r;
  }
  // The views that replaced a retrieved one, best match first.
  const want = new Map();
  for (const n of ids) {
    for (const newer of replacedBy.get(n) ?? []) {
      if (have.has(newer)) continue;
      const s = score.get(n);
      if (!want.has(newer) || want.get(newer).score < s.score) want.set(newer, s);
    }
  }
  const go = [...want.keys()].slice(0, SUPERSEDE_FOLLOW);
  if (!go.length) return 0;
  const rows = await q(env,
    `SELECT * FROM t1_notes WHERE lower(replace(notion_id, '-', '')) IN (${go.map(() => "?").join(",")})`, ...go);
  let added = 0;
  for (const n of rows) {
    // A note that does not ground is not quoted as his (ADR-0036).
    if ("grounds" in n && (n.grounds === 0 || n.grounds === false || n.grounds === "false")) continue;
    const node = nodeOf(n.notion_id);
    if (have.has(node)) continue;
    have.add(node);
    const s = want.get(node);
    candidates.push({ key: `note:${n.origin_ref}`, kind: "note", title: n.title, text: n.body,
      date: n.created ? String(n.created).slice(0, 10) : null, notion_id: n.notion_id || null, link: n.link || null,
      similarity: s?.score ?? 0, via: s?.via, replaces: replaces.get(node) ?? [] });
    added++;
  }
  return added;
}

export const AGAINST_EMPTY =
  "nothing the owner wrote that matched this claim carries a revision, correction, question or contrast cue. "
  + "That does NOT mean nobody disagrees: this record holds almost none of anyone else's views, "
  + "so search the web for outside dissent before treating the claim as unopposed.";

/**
 * `context_for` (ADR-0034): what associating an idea with the record needs, in one call.
 *
 * A fixed composition of reads the surface already has — notes and posts by
 * meaning, saves by meaning, `against`'s cue ranker over the same pool,
 * `neighbors` from the top note, and open threads by word overlap — with one
 * byte budget the server enforces and each row shown once. It stores nothing
 * and decides nothing: it labels whose words each section holds, and the
 * calling agent points out connections; the owner does the thinking (ADR-0013 §2).
 *
 * Rows come back flat, each tagged with its `section`, so the cap, the audit
 * row count and `has_more` mean what they mean on every other tool; the
 * per-section labels ride beside them in `sections`.
 */
export const CONTEXT_DEPTHS = {
  // Ordinary answers, often on a phone: small, and the owner's own record only.
  "quick": { bytes: 6000, excerpt: 500, notes: 3, others: 2, tensions: 2, linked: 3, threads: 2, hops: 1, suggested: false },
  // A sit-down dig. Under the 16KB cap with room for the envelope.
  "full": { bytes: 15500, excerpt: 1200, notes: 8, others: 6, tensions: 5, linked: 8, threads: 5, hops: 2, suggested: true },
};
// Each section's guaranteed share of the row budget, so one long note cannot
// push tensions or others' views out. What a section leaves unused is lent on.
const CONTEXT_SHARE = { notes: 0.34, others: 0.2, tensions: 0.2, linked: 0.13, threads: 0.13 };
export const CONTEXT_SECTIONS = Object.keys(CONTEXT_SHARE);
const CONTEXT_POOL = 48;
const CONTEXT_SAVES_POOL = 24;
// The counter-phrasing's own pool, for tensions only (ADR-0042). It shares the
// D1 bind list with the idea's pool, like `against`'s counter does.
const CONTEXT_COUNTER_POOL = 24;

/**
 * Does `idea` read like a stance rather than a topic? (ADR-0042)
 *
 * A caller that puts its own guess into the query ("therapists charging $300",
 * "strong convictions resist being misled") retrieves what agrees with the
 * guess, and every excerpt still checks out. The server has no model to write a
 * neutral phrasing or a counter, so it only notices the shape and says so.
 * Cheap and deterministic, so it errs both ways: a number in a quote the owner
 * gave is fine, and a stance worded as a bare topic slips past. Numbers and
 * strong verbs count in any form; a bare copula ("is", "are") only outside a
 * question, because "what is X?" is a topic and "X is Y" is a claim.
 */
export const STANCE_CUES = [
  // A price, a percentage, a count. A bare year is a topic ("music in 2019"), not a guess.
  { cue: "number", re: /[$€£¥]\s?\d[\d,.]*\w*|\d[\d,.]*\s?(?:%|percent\b)|\b(?!(?:19|20)\d\d\b)\d[\d,.]*\d|\b(?!(?:19|20)\d\d\b)\d\b/i },
  { cue: "assertion", re: /\b(should(?:n'?t)?|must|proves?|proved|proven|shows? that|showed|shown that|causes?|caused|resists?|resisted|beats?|outperforms?|undermines?|always|never|better than|worse than|more than|less than|the best|the worst)\b/i },
  { cue: "copula", question: false, re: /\b(is|are|was|were|isn'?t|aren'?t|wasn'?t|weren'?t|will|won'?t|can'?t|cannot|does|doesn'?t|do|don'?t)\b/i },
];
export function stanceCues(idea) {
  const s = String(idea ?? "").trim();
  const question = /\?\s*$/.test(s);
  return STANCE_CUES.filter((c) => !(question && c.question === false))
    .map((c) => ({ cue: c.cue, m: s.match(c.re) })).filter((x) => x.m)
    .map(({ cue, m }) => ({ cue, match: m[0].trim() }));
}
export const STANCE_NOTE = (cues) =>
  `\`idea\` reads like a stance, not a topic (${cues.map((c) => `${c.cue}: "${c.match}"`).join(", ")}). `
  + "A query that carries a guess retrieves what agrees with it. If this is your own guess, call again with "
  + "a neutral topic (the subject, no number or verdict), and pass `counter`, the opposite view in your words, "
  + "so tensions are retrieved around it too. If it is the owner's own claim or a quote they gave you, pass `counter`.";

export const CONTEXT_LABELS = {
  "notes": { class: "authored", tier: "T1",
    voice: "the owner's words verbatim — quote as theirs. kind 'draft' is a private note; kind 'published' is a post: link `url` rather than paraphrasing it back to them" },
  "others": { class: "intent", tier: "T0",
    voice: "other people's words (`text`, by `by`) — NEVER quote as the owner's. A save means it caught their attention, not that they agreed or finished it. Only `owner_note` is the owner's own words" },
  "tensions": { class: "derived", tier: "T2",
    voice: "`excerpt` is the owner's words verbatim; the selection and `why` are machine-computed. Cues match wording, not stance: YOU judge whether a row disagrees. `ref` points at a row shown above" },
  "linked": { class: "lens", tier: "T1 edges; T2 where `suggested`",
    voice: "how notes connect. A t1 hop is a link the owner made; a `suggested` row came through one machine similarity edge and is never the owner's claim. `ref` points at a row shown above" },
  "threads": { class: "intent", tier: "T1",
    voice: "questions the owner asked and has not closed — pointers to unfinished thinking, not positions" },
};
export const CONTEXT_EMPTY = {
  notes: "no note or post sits close to this — try notes_on with other words before concluding they never wrote about it",
  others: "no save sits close to this. Absence is not evidence nobody else has written on it",
  tensions: AGAINST_EMPTY,
  linked: "nothing links to the top note yet, or links are not published here",
  threads: "no open question shares words with this",
};

/** A verbatim window of `body` around the sentence sharing most words with the idea. */
export function bestPassage(body, words, max) {
  // Header, front-matter and quoted lines are never the passage (quotableLines).
  const text = quotableLines(body).replace(/\n{3,}/g, "\n\n").trim();
  if (text.length <= max) return text.trim();
  let best = null;
  for (const { s, at } of sentences(text)) {
    const w = contentWords(s);
    const n = [...words].filter((x) => w.has(x)).length;
    if (!best || n > best.n) best = { n, at, len: Math.min(s.length, max) };
  }
  const { at, len } = best && best.n > 0 ? best : { at: 0, len: 0 };
  const pad = Math.max(0, Math.floor((max - len) / 2));
  const from = at === 0 ? 0 : Math.max(0, at - pad);
  const to = Math.min(text.length, from + max);
  return (from > 0 ? "…" : "") + text.slice(from, to).trim() + (to < text.length ? "…" : "");
}

/** Word overlap with a little stemming: 'expansion' meets 'expansionism'. */
export function overlap(words, text) {
  const stem = (w) => (w.length >= 6 ? w.slice(0, 6) : w);
  const want = new Set([...words].map(stem));
  return [...new Set([...contentWords(text)].map(stem))].filter((w) => want.has(w)).length;
}

/**
 * Fit sections into one byte budget and one row cap. Each section first gets
 * its floor (its share of the budget); the leftover is then lent in section
 * order. Returns the kept rows, flat, and how many each section held back.
 */
export function fitSections(bySection, budget, rowCap) {
  const size = (r) => JSON.stringify(r).length + 1;
  const kept = Object.fromEntries(CONTEXT_SECTIONS.map((s) => [s, []]));
  const used = Object.fromEntries(CONTEXT_SECTIONS.map((s) => [s, 0]));
  let total = 0, count = 0;
  for (const s of CONTEXT_SECTIONS) {
    const floor = Math.floor(budget * CONTEXT_SHARE[s]);
    for (const r of bySection[s] ?? []) {
      if (count >= rowCap || used[s] + size(r) > floor) break;
      kept[s].push(r); used[s] += size(r); total += size(r); count++;
    }
  }
  for (const s of CONTEXT_SECTIONS) {
    for (const r of (bySection[s] ?? []).slice(kept[s].length)) {
      if (count >= rowCap || total + size(r) > budget) break;
      kept[s].push(r); total += size(r); count++;
    }
  }
  const held = Object.fromEntries(CONTEXT_SECTIONS.map((s) => [s, (bySection[s] ?? []).length - kept[s].length]));
  return { rows: CONTEXT_SECTIONS.flatMap((s) => kept[s]), kept, held, bytes: total };
}

export const TOOLS = {
  // ADR-0034. A lens: it owns no rows and joins notes, posts, saves, links and
  // threads; each section carries its own class and tier, so the answer as a
  // whole is never the owner's view.
  context_for: {
    class: "lens", domain: "*", kind: "mixed",
    reads: ["t1_notes", "t2_atom", "t1_post", "t0_raindrop", "t1_link", "t2_link", "t1_open_thread"],
    description:
      "USE THIS FIRST when the question is about an idea or about the owner's thinking — a few keywords, a question, a quote they want to connect to what they already think. It is for ASSOCIATING, not concluding: use it to point out connections ('this connects to your note X', 'this cuts against Y', 'this touches your open question Z') and at most offer a short pitch of an association worth exploring. Do NOT write a synthesis or conclusion for them — the thinking is theirs. One call returns what associating needs, each section labelled with whose words it holds: `notes` (their notes and published posts, verbatim — quote as theirs), `others` (saves: other people's words, never quote as the owner's; only `owner_note` is theirs), `tensions` (rows from their own record that might cut against the idea, with the cue that fired; a cue counts only in a sentence naming the idea's words — you judge whether they disagree), `linked` (notes connected to the top hit by links they made, or one machine suggestion, labelled) and `threads` (their open questions on it). Each row appears once; `ref` points back at it. depth 'quick' (default) is small and covers their own record only. depth 'full' is for a longer dig: bigger budgets and two-hop links — and in full mode ALSO search the web for outside views and label them as from the web, not their record. PASS A NEUTRAL TOPIC, NOT YOUR STANCE: `idea` is what retrieval searches around, so a guess in it ('therapists charging $300', 'strong convictions resist being misled') brings back what agrees with the guess while every excerpt still checks out — name the subject instead ('therapist fees', 'conviction and being misled'). Pass `counter`, the opposite view in your words, to also retrieve tensions around it; rows found that way carry `via: 'counter'`. When `idea` carries a number or an assertion and no `counter` is passed, the answer's `note` says so. Pass `seed` (a notion_id) to start the links from a specific note. EMPTY SECTIONS DO NOT MEAN NOBODY DISAGREES: the record holds almost no outside views. For the whole text of one note, follow up with notes_on(full:true). SAME-DAY GAP: the record is published nightly, so today's chats and notes are not in it yet — for thinking from today, also search past chats (or the owner's Notion Attention threads). Read-only: it stores nothing.",
    schema: {
      type: "object",
      properties: {
        idea: { type: "string", description: "The topic, question or keywords — neutral, not your guess or verdict (no numbers you assumed, no 'X is/should/proves Y'). A pasted quote the owner gave you is fine." },
        counter: { type: "string", description: "Optional: the opposite view, phrased by you. Tensions are also retrieved around it, so the record's pushback is not filtered through your own framing." },
        depth: { type: "string", description: "quick (default: ordinary answers, own record only) | full (a longer dig; also search the web for outside views)" },
        seed: { type: "string", description: "Optional notion_id of a note to start the linked section from." },
      },
      required: ["idea"],
    },
    async run(env, { idea, depth, seed, counter }, ctx) {
      counter = String(counter ?? "").trim() || null;
      const mode = String(depth ?? "").trim().toLowerCase() === "full" ? "full" : "quick";
      const B = CONTEXT_DEPTHS[mode];
      const words = contentWords(idea);
      const has = async (t) => (await q(env,
        "SELECT name FROM sqlite_master WHERE type='table' AND name = ?", t)).length > 0;
      const list = (xs) => xs.map(() => "?").join(",");
      const nid = (x) => String(x ?? "").replace(/-/g, "").toLowerCase();
      const available = Object.fromEntries(CONTEXT_SECTIONS.map((s) => [s, true]));
      const bySection = Object.fromEntries(CONTEXT_SECTIONS.map((s) => [s, []]));
      const scope = {};

      // ── one retrieval pool, shared by notes and tensions ──
      // Embedded once: the shown notes' spans are scored against it again below.
      const qvec = await embed(env, idea);
      const hits = (await search(env, idea, { k: CONTEXT_POOL, qvec })) ?? [];
      // The counter-phrasing's pool feeds tensions only (ADR-0042): `notes` stays
      // what sits near the idea, and a row near only the counter is never
      // presented as the owner's writing on the idea itself. As in `against`,
      // a row is `via: counter` when it sits closer to the counter than to the idea.
      const hitKey = (h) => `${h.kind}:${h.id ?? h.ref}`;
      const ideaScore = new Map(hits.map((h) => [hitKey(h), h.score]));
      const counterHits = counter
        ? ((await search(env, counter, { k: CONTEXT_COUNTER_POOL })) ?? [])
          .filter((h) => !(ideaScore.get(hitKey(h)) >= h.score))
        : [];
      const counterBy = new Map(counterHits.map((h) => [hitKey(h), h]));
      const pool = [...hits, ...counterHits.filter((h) => !ideaScore.has(hitKey(h)))];
      const atomIds = [...new Set(pool.filter((h) => h.kind === "atom").map((h) => h.id))];
      const atoms = new Map();
      if (atomIds.length && await has("t2_atom")) {
        for (const r of await q(env,
          `SELECT id, text, origin_ref FROM t2_atom WHERE id IN (${list(atomIds)})`, ...atomIds)) atoms.set(r.id, r);
      }
      const refs = [...new Set([
        ...pool.filter((h) => h.kind === "note").map((h) => h.ref),
        ...[...atoms.values()].map((a) => a.origin_ref),
      ].filter(Boolean))];
      const notes = new Map();
      if (refs.length) {
        for (const r of await q(env,
          `SELECT origin_ref, title, substr(COALESCE(created, ''), 1, 10) AS created, notion_id, link, body
           FROM t1_notes WHERE origin_ref IN (${list(refs)})`, ...refs)) notes.set(r.origin_ref, r);
      }
      const slugs = [...new Set(pool.filter((h) => h.kind === "post").map((h) => h.ref).filter(Boolean))];
      const postRows = new Map();
      if (slugs.length && await has("t1_post")) {
        for (const r of await q(env,
          `SELECT slug, title, url, substr(COALESCE(published, ''), 1, 10) AS published, body
           FROM t1_post WHERE slug IN (${list(slugs)})`, ...slugs)) postRows.set(r.slug, r);
      }

      // Group hits by source: a span and its note are one note; its best span
      // is the excerpt, because that is the passage that matched.
      const sources = new Map();
      const counterSources = new Map();   // near the counter only: tensions may name them, notes never show them
      const candidates = [];
      for (const h of pool) {
        const via = counterBy.has(hitKey(h)) ? "counter" : undefined;
        // A candidate's similarity is to the phrasing it sits closer to.
        const sim = via ? counterBy.get(hitKey(h)).score : h.score;
        let key, src, text;
        if (h.kind === "atom") {
          const a = atoms.get(h.id);
          const n = a && notes.get(a.origin_ref);
          if (!a) continue;
          key = `note:${a.origin_ref}`; text = a.text;
          // The atom is a verified span of his; the note around it may not be.
          src = { kind: "draft", title: n?.title ?? h.label, date: n?.created || null,
                  notion_id: n?.notion_id || h.notion_id || null, link: n?.link || null,
                  body: notHis(h) ? a.text : (n?.body ?? a.text), ref: a.origin_ref, mixed: notHis(h) };
          candidates.push({ key, kind: "span", text, date: src.date, similarity: sim, title: src.title, via });
        } else if (h.kind === "note") {
          const n = notes.get(h.ref);
          if (!n || notHis(h)) continue;   // `notes` is quoted as theirs
          key = `note:${h.ref}`; text = null;
          src = { kind: "draft", title: n.title, date: n.created || null, notion_id: n.notion_id || null,
                  link: n.link || null, body: n.body, ref: h.ref };
          candidates.push({ key, kind: "note", text: n.body, date: src.date, similarity: sim, title: n.title, via });
        } else if (h.kind === "post") {
          const p = postRows.get(h.ref);
          if (!p) continue;
          key = `post:${h.ref}`; text = null;
          src = { kind: "published", title: p.title, date: p.published || null,
                  url: p.url || postUrl(env, h.ref).url || null, body: p.body };
          candidates.push({ key, kind: "post", text: p.body, date: src.date, similarity: sim, title: p.title, via });
        } else continue;
        if (!ideaScore.has(hitKey(h))) { if (!counterSources.has(key)) counterSources.set(key, src); continue; }
        const had = sources.get(key);
        if (!had) sources.set(key, { ...src, key, score: h.score, span: text, spanScore: text ? h.score : -1 });
        else {
          had.score = Math.max(had.score, h.score);
          if (text && h.score > had.spanScore) { had.span = text; had.spanScore = h.score; }
        }
      }
      const ranked = [...sources.values()].sort((a, b) => b.score - a.score);
      if (seed) {
        // A seed note leads, whether or not the search found it.
        const sn = nid(seed);
        const i = ranked.findIndex((s) => nid(s.notion_id) === sn);
        if (i > 0) ranked.unshift(...ranked.splice(i, 1));
      }
      const shown = new Map();   // key -> short ref, for every row shown
      const shownNid = new Map(); // normalised notion_id -> short ref
      const shownTitle = new Map(); // normalised title -> short ref
      const clip = (s, n) => (s.length > n ? s.slice(0, n).trimEnd() + "…" : s);
      // Each shown note's excerpt is its best quotable span: every span of the
      // note is scored against the idea (the pool holds only a few of them),
      // headers, quoted lines, placeholders and bare headings are skipped, and
      // among the close ones the span naming the idea's words wins. A note with
      // no quotable span gets the passage sharing most words with the idea.
      const top = ranked.slice(0, B.notes);
      const spansOf = new Map();
      // A Mixed note's spans are verified his (ADR-0036), so they are scored too.
      const noteRefs = top.filter((s) => s.ref).map((s) => s.ref);
      // As many spans per note as one D1 bind list allows: a chat digest holds
      // dozens of short lines, and the vague ones crowd a small per-note cut.
      const per = Math.max(6, Math.floor(SPAN_BINDS / Math.max(1, noteRefs.length)));
      const scored = await scoreWithin(env, qvec, noteRefs, { per });
      const spanIds = [...new Set([...scored.values()].flat().map((x) => x.id))].slice(0, SPAN_BINDS);
      if (spanIds.length && await has("t2_atom")) {
        const textOf = new Map((await q(env,
          `SELECT id, text FROM t2_atom WHERE id IN (${list(spanIds)})`, ...spanIds)).map((r) => [r.id, r.text]));
        for (const [ref, xs] of scored)
          spansOf.set(ref, xs.filter((x) => textOf.has(x.id)).map((x) => ({ text: textOf.get(x.id), score: x.score })));
      }
      const excerptFor = (s) => {
        const pool = [...(spansOf.get(s.ref) ?? [])];
        if (s.span) pool.push({ text: s.span, score: s.spanScore });
        const pick = pickSpan(pool, words);
        if (pick) return clip(pick.text.trim(), B.excerpt);
        // A Mixed note's body is not his: only a verified span of it may stand.
        if (s.mixed) return s.span ? clip(s.span.trim(), B.excerpt) : null;
        return bestPassage(s.body, words, B.excerpt);
      };
      const titleKey = (t) => String(t ?? "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
      for (const s of top) {
        const ref = `N${shown.size + 1}`;
        shown.set(s.key, ref);
        if (s.notion_id) shownNid.set(nid(s.notion_id), ref);
        if (titleKey(s.title)) shownTitle.set(titleKey(s.title), ref);
        bySection.notes.push({
          section: "notes", ref, kind: s.kind, title: s.title || null, date: s.date,
          excerpt: excerptFor(s),
          ...(s.notion_id ? { notion_id: s.notion_id } : {}),
          ...(s.link ? { link: s.link } : {}),
          ...(s.url ? { url: s.url } : {}),
          similarity: s.score,
        });
      }
      scope.notes = `${sources.size} notes and posts near the idea; the closest ${Math.min(B.notes, ranked.length)} offered`;
      const excerptOf = new Map(bySection.notes.map((r) => [r.ref, r.excerpt]));

      // ── others' views: the saves index, never mixed into the owner's words ──
      if (await has("t0_raindrop")) {
        const COLS = `id, title, url, platform, nullif(by,'') AS by, nullif(note,'') AS owner_note,
                      substr(COALESCE(nullif(post_text,''), nullif(excerpt,''), ''), 1, ${Math.min(B.excerpt, 600)}) AS text,
                      substr(created,1,10) AS saved`;
        const sv = await search(env, idea, { k: CONTEXT_SAVES_POOL, index: "saves", prefix: SAVES_QUERY_PREFIX });
        let rows = [];
        let total = 0;
        if (sv?.length) {
          const score = new Map(sv.map((h) => [h.id, h.score]));
          const close = sv.filter((h) => h.score >= SAVES_WEAK_BELOW).map((h) => h.id);
          total = close.length;
          if (close.length) {
            rows = (await q(env, `SELECT ${COLS} FROM t0_raindrop WHERE id IN (${list(close)})`, ...close))
              .map((r) => ({ ...r, score: score.get(r.id) }))
              .sort((a, b) => b.score - a.score);
          }
          scope.others = `${total} saves sit close to the idea (similarity ≥ ${SAVES_WEAK_BELOW}); the closest ${Math.min(B.others, total)} offered`;
        } else {
          // No saves index here: words only, and said to be words only.
          const ws = [...words].slice(0, 4);
          if (ws.length) {
            const likes = ws.map((w) => likeOf(w));
            rows = await q(env,
              `SELECT ${COLS} FROM t0_raindrop
               WHERE ${likes.map(() => "(lower(title) LIKE ? OR lower(COALESCE(note,'')) LIKE ? OR lower(COALESCE(post_text,'')) LIKE ?)").join(" OR ")}
               ORDER BY created DESC, id LIMIT ?`, ...likes.flatMap((l) => [l, l, l]), B.others + 1);
          }
          total = rows.length;
          scope.others = "the saves index is not published here: matched by words only, newest first";
        }
        bySection.others = rows.slice(0, B.others).map(({ id: _id, score, ...r }) => ({
          section: "others", ...r, text_class: "others_words",
          ...(r.owner_note ? { owner_note_class: "authored" } : {}),
          ...(score != null ? { similarity: score } : {}),
        }));
      } else {
        available.others = false;
      }

      // ── tensions: `against`'s ranker over the same pool ──
      const posts = candidates.filter((c) => c.kind === "post")
        .map((c) => ({ key: c.key, title: c.title, date: c.date })).sort((a, b) => (a.date ?? "").localeCompare(b.date ?? ""));
      // Only cues in a sentence naming the idea's words count here: a stray "?"
      // elsewhere in a matched note is not a tension with this idea.
      // With a counter, a sentence naming the counter's words is near too.
      const cued = rankAgainst(candidates, counter ? `${idea} ${counter}` : idea, { posts, nearOnly: true });
      // A row retrieved for the counter needs no cue: sitting near the opposite
      // view is the reason to look at it. It comes after the cued rows, and the
      // best one is kept in view, so a counter the caller passed is never
      // crowded out of a two-row section.
      const cuedKeys = new Set(cued.map((r) => r.key));
      const counterWords = contentWords(counter ?? "");
      const near = [];
      for (const c of candidates.filter((x) => x.via === "counter" && !cuedKeys.has(x.key))
        .sort((a, b) => (b.similarity ?? 0) - (a.similarity ?? 0))) {
        if (cuedKeys.has(c.key)) continue;
        const plain = plainLines(c.text);
        if (!plain.trim()) continue;
        cuedKeys.add(c.key);
        near.push({ ...c, excerpt: bestPassage(plain, counterWords, AGAINST_EXCERPT),
                    why: ["near the counter: retrieved for the counter-phrasing, not for a cue in the text"] });
      }
      const tense = [...cued, ...near];
      const slots = tense.slice(0, B.tensions);
      if (counter && slots.length && !slots.some((r) => r.via === "counter")) {
        const best = tense.find((r) => r.via === "counter");
        if (best) slots[slots.length - 1] = best;
      }
      bySection.tensions = slots.map((r) => {
        const ref = shown.get(r.key);
        const src = sources.get(r.key) ?? counterSources.get(r.key);
        // A row shown above is referred to, not repeated; its cue sentence is
        // kept only when the excerpt above does not already hold it.
        const seen = ref && excerptOf.get(ref)?.includes(String(r.excerpt).replace(/^…|…$/g, "").trim());
        return {
          section: "tensions",
          ...(ref ? { ref } : { title: src?.title || r.title || null, date: r.date,
            ...(src?.notion_id ? { notion_id: src.notion_id } : {}), ...(src?.url ? { url: src.url } : {}) }),
          ...(seen ? {} : { excerpt: r.excerpt, excerpt_class: "authored" }),
          why: r.why,
          ...(r.via === "counter" ? { via: "counter" } : {}),
        };
      });
      scope.tensions = `${cued.length} of the ${candidates.length} retrieved rows carry a revision, correction, question or contrast cue in a sentence naming the ${counter ? "idea's or the counter's" : "idea's"} words`
        + (counter ? `; ${counterHits.length} retrieved rows sit closer to the counter-phrasing than to the idea, ${near.length} of them offered for that alone` : "");

      // ── linked: neighbors, seeded from `seed` or the top note ──
      const start = seed || ranked.find((s) => s.notion_id)?.notion_id || null;
      if (!(await has("t1_link")) && !(await has("t2_link"))) {
        available.linked = false;
      } else if (start) {
        const types = B.suggested ? "relation,wikilink,mention,supersedes,accepted,similar"
                                  : "relation,wikilink,mention,supersedes,accepted";
        const nb = await TOOLS.neighbors.run(env, { id: start, hops: B.hops, edge_types: types },
                                             { exposure: ctx?.exposure, limit: B.linked * 3 });
        const startRef = shownNid.get(nid(start));
        // A page with the same title as a note shown above is another copy of
        // it (a chat's digest beside the page of his words from that chat), not
        // a new connection: it is left out and counted.
        let copies = 0;
        bySection.linked = (nb.rows ?? []).filter((n) => !shownNid.has(nid(n.id)) || shownNid.get(nid(n.id)) !== startRef)
          .filter((n) => {
            const same = !shownNid.has(nid(n.id)) && shownTitle.has(titleKey(n.label));
            if (same) copies++;
            return !same;
          })
          .slice(0, B.linked).map((n) => {
            const ref = shownNid.get(nid(n.id));
            return {
              section: "linked", ...(ref ? { ref } : { id: n.id, kind: n.kind, label: n.label }),
              hops: n.hops, ...(n.suggested ? { suggested: true } : {}),
              why: n.path.map((p) => p.why).join(" → "),
            };
          });
        scope.linked = `${(nb.rows ?? []).length} nodes within ${B.hops} hop${B.hops > 1 ? "s" : ""} of ${startRef ?? start}${B.suggested ? ", at most one suggested edge per path" : ", links the owner made only"}`
          + (copies ? `; ${copies} with the same title as a note shown above left out as a copy of it` : "");
      } else {
        scope.linked = "no note with a Notion id to start from";
      }

      // ── threads: open questions sharing words with the idea ──
      if (await has("t1_open_thread")) {
        const open = await q(env,
          `SELECT question, substr(COALESCE(created,''),1,10) AS created FROM t1_open_thread
           WHERE state IS NULL OR lower(state) NOT IN ('closed','done','dismissed')
           ORDER BY created DESC, id LIMIT 400`);
        const matched = open.map((r) => ({ ...r, n: overlap(words, r.question) }))
          .filter((r) => r.n > 0).sort((a, b) => b.n - a.n || (b.created ?? "").localeCompare(a.created ?? ""));
        bySection.threads = matched.slice(0, B.threads).map(({ n: _n, ...r }) => ({ section: "threads", ...r }));
        scope.threads = `${matched.length} of ${open.length} open questions share a word with the idea`;
      } else {
        available.threads = false;
      }

      // ── one budget for everything ──
      const stance = counter ? [] : stanceCues(idea);
      const envelope = (fit) => ({
        idea, ...(counter ? { counter } : {}), depth: mode,
        sections: Object.fromEntries(CONTEXT_SECTIONS.map((s) => {
          const n = fit ? fit.kept[s].length : 0;
          const held = fit ? fit.held[s] : 0;
          return [s, {
            ...CONTEXT_LABELS[s], available: available[s], returned: n,
            ...(scope[s] ? { scope: scope[s] } : {}),
            ...(held > 0 ? { held_back: held } : {}),
            ...(available[s] && fit && n === 0 ? { note: CONTEXT_EMPTY[s] } : {}),
            ...(!available[s] ? { note: "this zone is held on this instance — not the same as nothing found" } : {}),
          }];
        })),
        note: (stance.length ? STANCE_NOTE(stance) + " " : "")
          + "Empty sections do not mean nobody disagrees: this record holds almost no outside views."
          + (mode === "full"
            ? " Full mode: also search the web for outside views, and label them as from the web, not their record."
            : " For a deeper dig, call again with depth 'full'.")
          + " For one note whole, use notes_on(full:true)."
          + " The record is published nightly: today's chats are not in it yet, so search past chats for them.",
      });
      const room = Math.max(1000, B.bytes - JSON.stringify(envelope(null)).length - 400);
      const fit = fitSections(bySection, room, pageSize(ctx));
      const held = Object.values(fit.held).reduce((a, b) => a + b, 0);
      return {
        rows: fit.rows,
        returned_count: fit.rows.length,
        has_more: held > 0,
        ...envelope(fit),
      };
    },
  },

  // ADR-0033. The ranking and `why` are machine-computed, so the tool is
  // derived (T2); every excerpt is the owner's verbatim words and says so.
  // ADR-0033. The ranking and `why` are machine-computed, so the tool is
  // derived (T2); every excerpt is the owner's verbatim words and says so.
  against: {
    class: "derived", domain: "mind", kind: "text",
    reads: ["t2_atom", "t1_notes", "t1_post", "t1_link"],
    description:
      "Rows from the owner's OWN record that might cut against a claim. Call it before endorsing or building on a claim they hold, or when their confidence is rising with no new evidence. Retrieves what `whats_relevant` would for the claim, then re-ranks by cues in the text — revision ('I was wrong', 'no longer', 'used to think'), correction ('actually'), open questions, contrast ('but', 'however'), and notes written after earlier ones or after a published post on the same topic. Each row carries `excerpt` (verbatim, the owner's words — quote it as theirs), `title`, `date`, a link (`notion_id`, `link` or `url`) and `why`, the cue that fired. When the same sentence appears in several notes it comes back once, and `also_in` names the other notes that hold it. A note the owner linked as replacing an earlier view (a Supersedes link) counts as a revision, and a match on a view they have since replaced brings back the view that replaced it; `supersedes` names the earlier view by title and `notion_id` — open it to read it, never quote its title as theirs. Lines quoted with `>` (pasted quotes, a register's wording) are never excerpted or cued on. The cues match wording, not stance: YOU judge whether a row actually disagrees, and many will not. Pass `counter`, your own phrasing of the opposite claim, to also retrieve around that. An empty result does not mean nobody disagrees — the record holds almost no outside views, so search the web for outside dissent.",
    schema: {
      type: "object",
      properties: {
        claim: { type: "string", description: "The claim to look for pushback on, in a sentence." },
        counter: { type: "string", description: "Optional: the opposite claim, phrased by you, to retrieve around as well." },
      },
      required: ["claim"],
    },
    async run(env, { claim, counter }, ctx) {
      const pool = new Map();
      const take = (hits, via) => {
        for (const h of hits ?? []) {
          const id = `${h.kind}:${h.id ?? h.ref}`;
          const had = pool.get(id);
          // `via` names whichever phrasing the row sits closer to.
          if (!had || h.score > had.score) pool.set(id, { ...h, via });
        }
      };
      take(await search(env, claim, { k: AGAINST_POOL }), "claim");
      if (counter) take(await search(env, counter, { k: AGAINST_COUNTER_POOL }), "counter");
      const hits = [...pool.values()];
      const scope = `${hits.length} rows retrieved for the claim${counter ? " and its counter" : ""}, re-ranked by text cues`;
      const voice = "`excerpt` is the owner's words verbatim (authored), never a `>`-quoted line; the order and `why` are machine-computed (derived) and say why a row surfaced, not that it disagrees; `title` and the titles in `supersedes` are labels (a register row's title can be its wording of the claim, not his), so name them, don't quote them as his";
      if (!hits.length) return { rows: [], returned_count: 0, has_more: false, scope, voice, note: AGAINST_EMPTY };

      const list = (xs) => xs.map(() => "?").join(",");
      const atomIds = [...new Set(hits.filter((h) => h.kind === "atom").map((h) => h.id))];
      const atoms = new Map();
      if (atomIds.length) {
        for (const r of await q(env,
          `SELECT id, text, origin_ref FROM t2_atom WHERE id IN (${list(atomIds)})`, ...atomIds)) atoms.set(r.id, r);
      }
      const refs = [...new Set([
        ...hits.filter((h) => h.kind === "note").map((h) => h.ref),
        ...[...atoms.values()].map((a) => a.origin_ref),
      ].filter(Boolean))];
      const notes = new Map();
      if (refs.length) {
        for (const r of await q(env,
          `SELECT origin_ref, title, substr(COALESCE(created, ''), 1, 10) AS created, notion_id, link, body
           FROM t1_notes WHERE origin_ref IN (${list(refs)})`, ...refs)) notes.set(r.origin_ref, r);
      }
      const slugs = [...new Set(hits.filter((h) => h.kind === "post").map((h) => h.ref).filter(Boolean))];
      const postRows = new Map();
      if (slugs.length) {
        for (const r of await q(env,
          `SELECT slug, title, url, substr(COALESCE(published, ''), 1, 10) AS published, body
           FROM t1_post WHERE slug IN (${list(slugs)})`, ...slugs)) postRows.set(r.slug, r);
      }

      const candidates = [];
      for (const h of hits) {
        if (h.kind === "atom") {
          const a = atoms.get(h.id);
          if (!a) continue;
          const n = notes.get(a.origin_ref);
          candidates.push({ key: `note:${a.origin_ref}`, kind: "span", title: n?.title ?? h.label, text: a.text,
            date: n?.created || null, notion_id: n?.notion_id || h.notion_id || null, link: n?.link || null,
            similarity: h.score, via: h.via });
        } else if (h.kind === "note") {
          const n = notes.get(h.ref);
          if (!n || notHis(h)) continue;   // an excerpt is quoted as theirs
          candidates.push({ key: `note:${h.ref}`, kind: "note", title: n.title, text: n.body,
            date: n.created || null, notion_id: n.notion_id || null, link: n.link || null,
            similarity: h.score, via: h.via });
        } else if (h.kind === "post") {
          const p = postRows.get(h.ref);
          if (!p) continue;
          candidates.push({ key: `post:${h.ref}`, kind: "post", title: p.title, text: p.body,
            date: p.published || null, url: p.url || postUrl(env, h.ref).url || null,
            similarity: h.score, via: h.via });
        }
      }
      // ── views he has replaced: Supersedes links (ADR-0033 amendment, 2026-12-04) ──
      // A note he linked as replacing an earlier view carries that revision as
      // a link, not as wording, so no cue finds it. And a match on the earlier
      // view, which no longer grounds (exo-me ADR-0025), points at the view that
      // replaced it: that is the row that cuts against the claim.
      const followed = await followSupersedes(env, hits, notes, candidates);
      const posts = candidates.filter((c) => c.kind === "post")
        .map((c) => ({ key: c.key, title: c.title, date: c.date })).sort((a, b) => (a.date ?? "").localeCompare(b.date ?? ""));
      const ranked = rankAgainst(candidates, claim, { posts });

      const rows = ranked.map((r) => ({
        kind: r.kind,
        title: r.title || null,
        excerpt: r.excerpt,
        excerpt_class: "authored",
        date: r.date,
        ...(r.notion_id ? { notion_id: r.notion_id } : {}),
        ...(r.link ? { link: r.link } : {}),
        ...(r.url ? { url: r.url } : {}),
        why: r.why,
        ...(r.replaces ? { supersedes: r.replaces } : {}),
        ...(r.also_in ? { also_in: r.also_in } : {}),
        similarity: r.similarity,
        ...(r.via === "counter" ? { via: "counter" } : {}),
      }));
      const out = { ...cap(rows, ctx), scope: followed ? `${scope}; ${followed} later view${followed === 1 ? "" : "s"} added by following Supersedes links` : scope,
                    voice, order: "cue weight, then similarity" };
      if (!rows.length) out.note = [out.note, AGAINST_EMPTY].filter(Boolean).join(" · ");
      else out.note = [out.note, "an empty or short list is not evidence of agreement: the record holds almost no outside views — search the web for outside dissent"].filter(Boolean).join(" · ");
      return out;
    },
  },

  whats_relevant: {
    class: "derived", domain: "mind", kind: "vector",
    reads: ["t2_atom", "t1_notes", "t1_post"],
    description:
      "What has the owner written that bears on a topic? Searches their notes and the verbatim spans lifted from them, by meaning. For an idea or their thinking, call `context_for` first — it includes this search plus saves, tensions, links and open threads; use this for a plain search by meaning. A note or span carries `notion_id`, the Notion page it lives on: open it with the Notion tool's fetch, or link it as https://www.notion.so/<notion_id>. Not for consumption questions: what they listened to, watched, read, rated, saved or own lives in the culture tools (`ratings`, `albums`, `around_the_time`, `saves`, `collection`, `places`), and notes only hold what they wrote about it.",
    schema: {
      type: "object",
      properties: { topic: { type: "string", description: "A topic, question, or phrase." } },
      required: ["topic"],
    },
    async run(env, { topic }, ctx) {
      const hits = await search(env, topic, { k: probe(ctx) });
      // A post hit is the one kind that has somewhere to send a reader. Its ref is
      // the slug, and the permalink is a pure function of it, so the link costs
      // no round trip — and an answer with a link beats one that paraphrases
      // an essay back at its own author.
      return cap(
        hits.map((h) => ({
          kind: h.kind,
          text: h.label,
          score: h.score,
          ...(h.kind === "post" ? postUrl(env, h.ref) : {}),
          ...(h.notion_id ? { notion_id: h.notion_id } : {}),
          ...(h.kind === "note" && notHis(h) ? { voice: "mixed" } : {}),
        }))
      );
    },
  },

  notes_on: {
    class: "authored", domain: "mind", kind: "text",
    reads: ["t1_notes"],
    description:
      "The owner's notes about a topic. Returns titles by default — a map of what exists rather than contents. A note digested from a claude.ai chat carries `link`, the chat itself, for when the owner wants the conversation back. Every note that lives in Notion carries `notion_id`: open it with the Notion tool's fetch, or link it as https://www.notion.so/<notion_id>. Pass full:true for the entire text of the single best match. Not for consumption questions: what they played, watched, read, rated, saved or own is answered by the culture tools (`ratings`, `albums`, `around_the_time`, `saves`, `collection`, `places`), not by notes.",
    schema: {
      type: "object",
      properties: {
        topic: { type: "string" },
        full: { type: "boolean", description: "Return one whole note instead of a list of titles." },
      },
      required: ["topic"],
    },
    async run(env, { topic, full }, ctx) {
      if (full) {
        const one = await readOne(env, {
          topic, kind: "note", table: "t1_notes", key: "origin_ref", missing: "note",
          // `source` and `uuid` are the join key back to wherever this note came
          // out of (ADR-0020). A caller holding that system's own MCP server can
          // match this row to the live page instead of treating the two as two
          // notes — which is the whole difference between a second source and a
          // second copy.
          // `link` is the claude.ai chat a Chat digest was written from; empty
          // on every other note.
          select: "title, folder, created, source, uuid, notion_id, link, body",
          onClip: (_r, kept, total) =>
            `body truncated to ${kept} of ${total} chars — this is one of the owner's longer notes; ask about a specific part of it rather than requesting it again`,
        });
        const peer = peerFor(ctx?.surface, one.rows?.[0]?.source);
        if (!peer) return one;
        // Stated once, on the row it applies to, and it is a fact rather than an
        // instruction: this note is also live over there. Whether that means
        // re-read it, cite it, or ignore the duplication is the agent's call —
        // it knows what is already in its context and we do not (ADR-0013 §2).
        const where = one.rows[0].uuid ? `\`${one.rows[0].uuid}\`` : "an untracked page";
        const said = `also live in ${peer.server} as ${where} — this copy is the filed `
          + `and indexed one, that copy is the current one`;
        return { ...one, peer, note: [one.note, said].filter(Boolean).join("; ") };
      }
      const hits = await search(env, topic, { k: probe(ctx), kind: "note" });
      // `link` is set only on Chat digests: the claude.ai chat behind the note.
      const out = cap(hits.map((h) => ({ title: h.label, score: h.score,
        ...(h.link ? { link: h.link } : {}), ...(h.notion_id ? { notion_id: h.notion_id } : {}),
        ...(notHis(h) ? { voice: "mixed" } : {}) })));
      if (hits.some(notHis)) out.note = [out.note, `voice ${NOT_HIS}`].filter(Boolean).join(" · ");
      return out;
    },
  },

  open_threads: {
    class: "intent", domain: "mind", kind: "pointer",
    reads: ["t1_open_thread"],
    description:
      "Questions the owner has asked themselves and not closed. The best single source of what they are currently chewing on.",
    schema: { type: "object", properties: {} },
    async run(env, _args, ctx) {
      const rows = await q(
        env,
        `SELECT question, state FROM t1_open_thread
         WHERE state IS NULL OR lower(state) NOT IN ('closed','done','dismissed')
         ORDER BY created DESC, id LIMIT ?`,
        probe(ctx)
      );
      return cap(rows.map((r) => ({ question: r.question })));
    },
  },

  memories: {
    class: "authored", domain: "mind", kind: "text",
    // ADR-0030. Only Confirmed rows are in the projection at all — publish
    // drops Pending and Superseded-by-status rows before anything leaves — so
    // every row here is one the owner said yes to, which is what makes the
    // class `authored` even where a model drafted the wording. `quote` is the
    // owner's own words where the row has some; `memory` may be a paraphrase.
    reads: ["t1_memory"],
    description:
      "Standing facts, preferences and decisions about the owner that they confirmed one by one in their memories database: who they are, what they like, what they have decided, the people and projects in their life. Filter by `subject` (who or what it is about), `type` (Fact | Preference | Decision | Person | Project) or `text` (words in the memory, its subject or its quote). Each row carries its `status`, its `source` and `source_link` back to where it came from, and `notion_id`, the row itself. `quote` is the owner's verbatim words where the row has some; `memory` is the confirmed line, whose wording may have been drafted for their approval, so quote `quote` as theirs and report `memory` as what they confirmed. Rows another row has replaced are left out unless include_superseded:true, and then marked superseded. Read-only: to save a new memory, write it to the Notion database, never here. For what they WROTE at length on a topic, use notes_on.",
    schema: {
      type: "object",
      properties: {
        subject: { type: "string", description: "Who or what the memory is about; matched as a substring." },
        type: { type: "string", description: "Fact | Preference | Decision | Person | Project" },
        text: { type: "string", description: "Words to find in the memory, its subject or its quote." },
        include_superseded: { type: "boolean", description: "Also return confirmed rows that a newer row has replaced, marked superseded." },
        order: { type: "string", description: "recent (default, newest synced first) | oldest" },
      },
    },
    async run(env, { subject, type, text, include_superseded, order }, ctx) {
      const by = ordering(order, {
        recent: "COALESCE(nullif(synced_at,''), created) DESC, memory",
        oldest: "COALESCE(nullif(synced_at,''), created) ASC, memory",
      });
      const subj = subject ? likeOf(subject) : null;
      const words = text ? likeOf(text) : null;
      const rows = await q(
        env,
        `SELECT memory, subject, COALESCE(quote,'') AS quote, type, status,
                COALESCE(superseded, 0) AS superseded, authorship,
                source_kind AS source, source_path, source_link,
                substr(COALESCE(nullif(synced_at,''), created, ''), 1, 10) AS synced,
                notion_id
         FROM t1_memory
         WHERE status = 'Confirmed'
           AND (? OR NOT COALESCE(superseded, 0))
           AND (? IS NULL OR lower(COALESCE(subject,'')) LIKE ?)
           AND (? IS NULL OR lower(COALESCE(type,'')) = lower(?))
           AND (? IS NULL OR lower(memory) LIKE ? OR lower(COALESCE(subject,'')) LIKE ?
                          OR lower(COALESCE(quote,'')) LIKE ?)
         ORDER BY ${by.sql}, id
         LIMIT ?`,
        include_superseded ? 1 : 0,
        subj, subj,
        type ?? null, type ?? "",
        words, words, words, words,
        probe(ctx)
      );
      const shaped = rows.map((r) => ({
        ...r,
        superseded: Boolean(r.superseded) && r.superseded !== "false",
        ...(r.quote ? {} : { quote: null }),
      }));
      const [span] = await q(env,
        `SELECT count(*) AS n FROM t1_memory
         WHERE status = 'Confirmed' AND NOT COALESCE(superseded, 0)`);
      const out = ordered({
        ...cap(shaped, ctx),
        scope: `${span?.n ?? 0} standing memories, confirmed by the owner`,
        voice: "`quote` is the owner's words verbatim; `memory` is the line they confirmed, which may have been drafted for them",
      }, by);
      if (rows.length === 0 && (subject || type || text)) {
        out.note = [out.note, "no confirmed memory matched — for what they have written about it, try notes_on"]
          .filter(Boolean).join(" · ");
      }
      return out;
    },
  },

  neighbors: {
    class: "lens", domain: "*", kind: "mixed",
    // ADR-0032. A lens: the edges join rows the other tools own — notes and
    // standing memories — and the answer is about how they connect, not about
    // any one zone. Two tiers of edge and they are never blurred: a t1 edge is
    // a link the owner made and is followed freely; a t2 edge is a machine's
    // similarity suggestion and a path may cross at most ONE, so a chain of
    // suggestions can never pass for a connection the owner drew.
    reads: ["t1_link", "t2_link"],
    description:
      "How the owner's notes and standing memories connect. Starting from one node, walks links outward up to `hops` steps (default 1, max 3) and returns every node reached with the path that got there and, for each hop, WHY the link exists: `edge_type` (relation, wikilink, mention, supersedes, accepted, similar), `via` (the Notion property, the [[title]], the score) and `tier`. Tier t1 is a link the owner made; tier t2 is a similarity suggestion a machine made, never the owner's claim, and a path crosses at most one of those. Start from `id` — the `notion_id` that notes_on, whats_relevant and memories return — or from `title`, matched against note titles and memory text. `edge_types` narrows which links to follow (e.g. 'relation,wikilink' for only links the owner made). Read-only: to link two things, link them in Notion.",
    schema: {
      type: "object",
      properties: {
        id: { type: "string", description: "A node id: a Notion page id (notion_id) or a `ref:` id from a previous neighbors answer." },
        title: { type: "string", description: "Instead of id: words from a note title or a memory." },
        hops: { type: "number", description: "How far to walk, 1-3 (default 1)." },
        edge_types: { type: "string", description: "Comma-separated: relation, wikilink, mention, supersedes, accepted, similar. Default all." },
      },
    },
    async run(env, { id, title, hops, edge_types }, ctx) {
      const KNOWN = ["relation", "wikilink", "mention", "supersedes", "accepted", "similar"];
      const asked = (Array.isArray(edge_types) ? edge_types : String(edge_types ?? "").split(","))
        .map((t) => t.trim().toLowerCase()).filter(Boolean);
      const types = asked.length ? KNOWN.filter((t) => asked.includes(t)) : KNOWN;
      const unknown = asked.filter((t) => !KNOWN.includes(t));
      const depth = Math.max(1, Math.min(3, Number.isInteger(hops) ? hops : 1));
      const has = async (t) => (await q(env,
        "SELECT name FROM sqlite_master WHERE type='table' AND name = ?", t)).length > 0;
      const t1 = await has("t1_link");
      const t2 = types.includes("similar") && await has("t2_link");
      if (!t1 && !t2) return { rows: [], note: "no links are published on this instance" };

      const COLS = "src, dst, edge_type, via, src_kind, src_label, dst_kind, dst_label";
      const norm = (x) => { const v = String(x ?? "").trim(); return v.startsWith("ref:") ? v : v.replace(/-/g, "").toLowerCase(); };
      let start = id ? norm(id) : null;
      let startLabel = null;
      if (!start && title) {
        const like = likeOf(title);
        // Shortest matching label first: 'walking' should find the memory
        // that says it, not a long note that mentions it in passing.
        const hits = [
          ...(t1 ? await q(env,
            `SELECT node, label FROM (
               SELECT src AS node, src_label AS label FROM t1_link WHERE lower(src_label) LIKE ?
               UNION SELECT dst, dst_label FROM t1_link WHERE lower(dst_label) LIKE ?)
             ORDER BY length(label), node LIMIT 1`, like, like) : []),
          ...(t2 ? await q(env,
            `SELECT node, label FROM (
               SELECT src AS node, src_label AS label FROM t2_link WHERE lower(src_label) LIKE ?
               UNION SELECT dst, dst_label FROM t2_link WHERE lower(dst_label) LIKE ?)
             ORDER BY length(label), node LIMIT 1`, like, like) : []),
        ].sort((a, b) => a.label.length - b.label.length || (a.node < b.node ? -1 : 1));
        const [hit] = hits;
        if (!hit) return { rows: [], note: `no linked note or memory matches '${title}' — it may have no links yet; try notes_on or memories for its id` };
        start = hit.node; startLabel = hit.label;
      }
      if (!start) return { rows: [], error: "pass id or title" };

      // One frontier per hop. A state is (node, whether its path already used
      // a t2 edge); a node reached by an owner-only path is never revisited by
      // a path that needed a suggestion, which is the stronger claim.
      const FRONTIER = 40;   // 2 binds each + types: under D1's 100-parameter cap
      const reached = new Map([[start, { t2: false, path: [] }]]);
      let frontier = [start];
      const out = [];
      const placeholders = (n) => Array(n).fill("?").join(",");
      for (let hop = 1; hop <= depth && frontier.length; hop++) {
        const ids = frontier.slice(0, FRONTIER);
        const tps = types.filter((t) => t !== "similar");
        const edges = [];
        if (t1 && tps.length) {
          edges.push(...(await q(env,
            `SELECT ${COLS}, NULL AS score, 't1' AS tier FROM t1_link
             WHERE (src IN (${placeholders(ids.length)}) OR dst IN (${placeholders(ids.length)}))
               AND edge_type IN (${placeholders(tps.length)})
             ORDER BY src, dst, edge_type, via LIMIT 400`, ...ids, ...ids, ...tps)));
        }
        if (t2) {
          edges.push(...(await q(env,
            `SELECT ${COLS}, score, 't2' AS tier FROM t2_link
             WHERE src IN (${placeholders(ids.length)}) OR dst IN (${placeholders(ids.length)})
             ORDER BY score DESC, src, dst LIMIT 400`, ...ids, ...ids)));
        }
        const next = [];
        for (const node of ids) {
          const from = reached.get(node);
          for (const e of edges) {
            if (e.src !== node && e.dst !== node) continue;
            const forward = e.src === node;
            const other = forward ? e.dst : e.src;
            const viaT2 = e.tier === "t2";
            if (viaT2 && from.t2) continue;                    // one suggestion per path
            const seen = reached.get(other);
            const t2used = from.t2 || viaT2;
            if (seen && (!seen.t2 || t2used)) continue;      // already reached as well or better
            const step = {
              from: node, to: other, edge_type: e.edge_type, via: e.via, tier: e.tier,
              direction: forward ? "out" : "in",
              why: viaT2 ? `suggested: similar text (${e.via}), not a link the owner made`
                         : `a link the owner made (${e.edge_type}: ${e.via})`,
              ...(viaT2 && e.score != null ? { score: e.score } : {}),
            };
            const path = [...from.path, step];
            if (!seen) {
              out.push({ id: other, kind: forward ? e.dst_kind : e.src_kind,
                         label: forward ? e.dst_label : e.src_label, hops: hop, suggested: t2used, path });
              next.push(other);
            } else {
              // A t2 path was the first way in; an owner-only one replaces it.
              const row = out.find((r) => r.id === other);
              if (row) Object.assign(row, { hops: hop, suggested: false, path });
            }
            reached.set(other, { t2: t2used, path });
            if (!startLabel && node === start) startLabel = forward ? e.src_label : e.dst_label;
          }
        }
        frontier = next;
      }
      out.sort((a, b) => a.hops - b.hops || Number(a.suggested) - Number(b.suggested) || (a.id < b.id ? -1 : 1));
      return {
        ...cap(out, ctx),
        start: { id: start, label: startLabel },
        hops: depth,
        edge_types: types,
        rule: "t1 edges are links the owner made and are followed freely; a path crosses at most one t2 (suggested) edge",
        ...(unknown.length ? { note: `ignored unknown edge types: ${unknown.join(", ")}` } : {}),
        ...(out.length === 0 ? { note: "nothing links to this node yet" } : {}),
      };
    },
  },

  verdicts: {
    class: "authored", domain: "culture", kind: "text",
    reads: ["t1_verdicts"],
    description:
      "The owner's written opinions on books, films, tv and music — in their own words, with reasoning. The highest-signal material here for judging how they think. Ordered by the rating they gave, highest first: this is the one authored zone carrying no date at all, so recency is not a question these rows can answer.",
    schema: {
      type: "object",
      properties: { kind: { type: "string", description: "books | films | tv | music" } },
    },
    async run(env, { kind }, ctx) {
      // `ORDER BY created DESC` here was a no-op that read like a promise.
      // media-verdicts.json carries no date and the loader never invents one, so
      // every row's `created` is NULL, the sort fell straight through to `id` —
      // a content hash — and ten opinions came back in hash order under a
      // heading that said newest first. The rating is the fact these rows do
      // hold, and it arrives as TEXT off a JSON file, so it is cast rather than
      // compared as a string ('9.5' sorts above '10').
      const sort = "CAST(nullif(rating,'') AS REAL) DESC, subject";
      const rows = kind
        ? await q(env, `SELECT subject, kind, rating, note FROM t1_verdicts WHERE kind = ?
            ORDER BY ${sort}, id LIMIT ?`, kind, probe(ctx))
        : await q(env, `SELECT subject, kind, rating, note FROM t1_verdicts
            ORDER BY ${sort}, id LIMIT ?`, probe(ctx));
      return { ...cap(rows, ctx), order: "rated" };
    },
  },

  taste: {
    class: "revealed", domain: "culture", kind: "event",
    reads: ["t0_music", "t2_affinity"],
    // The scrobble stream is what this tool is ABOUT; `mentions` is colour on it
    // (ADR-0023 §2). t2_affinity joins t0_music to t1_notes, so a tool that
    // always returned that one integer was always as private as the notes — a
    // twenty-row answer off a profile-grade record that allows a hundred. The
    // grade now follows the subject, and the colour costs its own call.
    readsFor: ({ with_mentions }) =>
      with_mentions ? ["t0_music", "t2_affinity"] : ["t0_music"],
    description:
      "What the owner actually listens to, straight off the scrobble stream \u2014 revealed preference, as distinct from what they say. The tail is long and quiet: this counts every artist the record has ever heard, most of them played a handful of times, and a truncated answer is the TOP of that list rather than the whole of it. Do not read a short answer as a narrow taste \u2014 `scope` says how many artists it was drawn from, and the ones you did not get are the quiet ones. Pass `artist` to ask whether one act is in there at all, `since`/`until` for a period instead of a lifetime, and order='recent' for what they have been reaching for lately, which is a different list from the all-time count. For recommendations or 'which albums', use `albums` or `unheard`. Don't make one call per artist to compare several acts: one unfiltered call already ranks every act, with `since` for a period.",
    schema: {
      type: "object",
      properties: {
        artist: { type: "string", description: "One act by name, matched anywhere in the string. The way to ask 'do they listen to this at all' rather than 'is this in their top twenty'." },
        since: { type: "string", description: "ISO date; only plays on or after it." },
        until: { type: "string", description: "ISO date; only plays on or before it." },
        order: { type: "string", description: "played (default, most plays first) | recent (last reached for) | oldest (fell out of rotation longest ago)" },
        with_mentions: { type: "boolean", description: "Also say how many of the owner's notes name each artist. Reads their notes, so the call is graded private and returns fewer rows." },
      },
    },
    async run(env, { artist, since, until, order, with_mentions }, ctx) {
      const like = artist ? likeOf(artist) : null;
      // Three facts per artist, so all three axes come off one scan. `plays`
      // alone could not say what fell OUT of rotation, and that is most of what
      // "lately" means against a decade of scrobbles.
      const by = ordering(order, {
        played: "plays DESC, last_played DESC",
        recent: "last_played DESC, plays DESC",
        oldest: "last_played ASC, plays DESC",
      });
      const where = `WHERE (? IS NULL OR lower(artist) LIKE ?)
           AND (? IS NULL OR substr(created,1,10) >= ?)
           AND (? IS NULL OR substr(created,1,10) <= ?)`;
      const binds = [like, like, since ?? null, since ?? null, until ?? null, until ?? null];

      const rows = await q(
        env,
        `SELECT artist, count(*) AS plays,
                substr(min(created),1,10) AS first_played,
                substr(max(created),1,10) AS last_played
         FROM t0_music
         ${where}
         GROUP BY artist
         ORDER BY ${by.sql}, artist
         LIMIT ?`,
        ...binds, probe(ctx)
      );

      // What the rows were drawn FROM, counted rather than implied (ADR-0023
      // §1). "Twenty artists" is a fact about the cap; "twenty of 2,314" is the
      // fact a reader needs before saying anything about the shape of a taste.
      const [scope] = await q(
        env,
        `SELECT count(*) AS plays, count(DISTINCT artist) AS artists,
                substr(min(created),1,10) AS first, substr(max(created),1,10) AS last
         FROM t0_music ${where}`,
        ...binds
      );

      if (!scope?.plays) {
        return {
          rows: [], returned_count: 0, has_more: false, scope: "0 plays matched",
          note: artist
            ? `nothing scrobbled by anything matching '${artist}' \u2014 this record is one service's stream, so absence means it was never scrobbled, not that they have never heard it`
            : "nothing scrobbled in that window \u2014 check last_logged from consumption, the exports lag",
        };
      }

      const out = rows.map((r) => ({ ...r }));
      const extra = [];
      if (with_mentions) {
        // A LEFT JOIN would be one query, but the affinity zone has a plays
        // floor, so a missing row there is ambiguous in a way a coalesced zero
        // would hide. Attach what exists and say what a gap means.
        const seen = await q(env, `SELECT artist, mentions FROM t2_affinity WHERE mentions > 0`);
        const m = new Map(seen.map((r) => [r.artist, r.mentions]));
        for (const r of out) if (m.has(r.artist)) r.mentions = m.get(r.artist);
        extra.push("mentions comes from the affinity zone, which holds only artists over a hundred lifetime plays \u2014 a row with no count is a quiet artist, not an unmentioned one");
      }

      const capped = cap(out, ctx);
      const note = [capped.note, ...extra].filter(Boolean).join(" \u00b7 ");
      const span = scope.first === scope.last ? scope.first : `${scope.first} \u2192 ${scope.last}`;
      const plural = (n, one) => `${n} ${n === 1 ? one : one + "s"}`;
      return ordered({
        ...capped,
        scope: `${plural(scope.plays, "play")} by ${plural(scope.artists, "artist")}, ${span}`,
        ...(note ? { note } : {}),
      }, by);
    },
  },

  albums: {
    class: "revealed", domain: "culture", kind: "event",
    reads: ["t0_music", "t0_music_tag", "t1_collection"],
    // The scrobbles and the tags are both profile-grade; the shelf is private.
    // Ownership is colour on a listening answer, so it costs its own call and
    // a tighter cap rather than dragging every album question down to twenty.
    readsFor: ({ owned }) =>
      owned ? ["t0_music", "t0_music_tag", "t1_collection"] : ["t0_music", "t0_music_tag"],
    description:
      "The records the owner has played, one row per album, with what other listeners call each one. `tags` are Last.fm's crowd tags — genre and scene words like rage, hardcore, ambient, shoegaze — from the album itself where it has any and from the artist otherwise; `tag_source` says which, and an artist's tags are coarse (a quiet record by a loud act inherits the loud tags). Use it to find records by what they SOUND like: translate a mood ('high energy', 'something to focus to') into tags, pass them as `tags`, and judge the candidates yourself. Call with vocabulary:true first to see which tags this record actually uses — a word outside it cannot match. `unplayed_since` reaches what fell out of rotation; `min_plays` drops one-listen records. Plays with no album string are not here; `taste` counts them by artist.",
    schema: {
      type: "object",
      properties: {
        tags: { type: "string", description: "Comma-separated tags; an album matches if ANY of them appears in its tags (substring, so 'punk' matches 'hardcore punk')." },
        artist: { type: "string", description: "One act, matched anywhere in the name." },
        since: { type: "string", description: "ISO date; count only plays on or after it." },
        until: { type: "string", description: "ISO date; count only plays on or before it." },
        min_plays: { type: "integer", description: "Only albums played at least this many times in the window." },
        unplayed_since: { type: "string", description: "ISO date; only albums not played on or after it — what has been sitting." },
        order: { type: "string", description: "played (default, most plays first) | recent (last played) | oldest (longest since played)" },
        owned: { type: "boolean", description: "Mark albums owned on vinyl. Reads the owner's inventory, so the call is graded private and returns fewer rows." },
        vocabulary: { type: "boolean", description: "Return the tags themselves — how many albums and plays carry each — instead of albums. Honours the other filters." },
      },
    },
    async run(env, { tags, artist, since, until, min_plays, unplayed_since, order, owned, vocabulary }, ctx) {
      const like = artist ? likeOf(artist) : null;
      const wanted = String(tags ?? "")
        .split(",").map((t) => t.trim().toLowerCase()).filter(Boolean).slice(0, 12);
      const floor = Number.isInteger(min_plays) && min_plays > 1 ? min_plays : 1;

      // Album first, artist second, and the row says which answered. Folding the
      // fallback into the record would hide which claim a row is making.
      const EFFECTIVE = `CASE WHEN ta.status = 'ok' THEN ta.tags WHEN tr.status = 'ok' THEN tr.tags END`;
      const SOURCE = `CASE WHEN ta.status = 'ok' THEN 'album' WHEN tr.status = 'ok' THEN 'artist' END`;
      // Grouped on the folded strings so casing variants of one record are one
      // row. The tag zone stores its keys pre-folded the same way (SQLite's
      // ASCII-only lower, space-only trim), so the join is plain equality
      // SQLite can auto-index, rather than a fold of both sides per pair.
      const base = `
        WITH a AS (
          SELECT min(artist) AS artist, min(album) AS album,
                 lower(trim(artist)) AS la, lower(trim(album)) AS lal,
                 count(*) AS plays,
                 substr(min(created),1,10) AS first_played,
                 substr(max(created),1,10) AS last_played,
                 -- One row per group key, so this is the total-order tiebreak.
                 lower(trim(artist)) || char(31) || lower(trim(album)) AS id
          FROM t0_music
          WHERE album IS NOT NULL AND trim(album) <> ''
            AND (? IS NULL OR lower(artist) LIKE ?)
            AND (? IS NULL OR substr(created,1,10) >= ?)
            AND (? IS NULL OR substr(created,1,10) <= ?)
          GROUP BY 3, 4
          HAVING count(*) >= ?
        ),
        t AS (
          SELECT a.*, ${EFFECTIVE} AS tags, ${SOURCE} AS tag_source
          FROM a
          LEFT JOIN t0_music_tag ta
            ON ta.artist_key = a.la AND ta.album_key = a.lal AND ta.level = 'album'
          LEFT JOIN t0_music_tag tr
            ON tr.artist_key = a.la AND tr.level = 'artist'
          WHERE (? IS NULL OR a.last_played < ?)
        )`;
      const binds = [like, like, since ?? null, since ?? null, until ?? null, until ?? null,
                     floor, unplayed_since ?? null, unplayed_since ?? null];
      const tagWhere = wanted.length
        ? `WHERE (${wanted.map(() => "t.tags LIKE ?").join(" OR ")})` : "";
      const tagBinds = wanted.map((w) => clipLike(`%${w}%`));

      // What the rows were drawn FROM (ADR-0023 §1): how many albums the window
      // holds, and how many of them no tag filter could ever reach.
      const [scope] = await q(
        env,
        `${base} SELECT count(*) AS albums, sum(t.plays) AS plays,
                        sum(t.tag_source = 'album') AS by_album,
                        sum(t.tag_source = 'artist') AS by_artist,
                        sum(t.tag_source IS NULL) AS untagged
                 FROM t`,
        ...binds
      );
      if (!scope?.albums) {
        return {
          rows: [], returned_count: 0, has_more: false, scope: "0 albums matched",
          note: artist
            ? `no album by anything matching '${artist}' in that window — this is one service's stream, so absence means never scrobbled with an album name, not never heard`
            : "no albums in that window — check last_logged from consumption, the exports lag",
        };
      }
      const coverage = `${scope.by_album} tagged by album, ${scope.by_artist} by artist only, ${scope.untagged} untagged`;

      if (vocabulary) {
        // Split in JS: SQLite has no string_split, and a recursive CTE over a
        // few thousand short strings is more machinery than it saves.
        const all = await q(env, `${base} SELECT t.tags, t.plays FROM t ${tagWhere}`, ...binds, ...tagBinds);
        const count = new Map();
        for (const r of all) {
          for (const tag of String(r.tags ?? "").split(",").map((s) => s.trim()).filter(Boolean)) {
            const c = count.get(tag) ?? { tag, albums: 0, plays: 0 };
            c.albums += 1; c.plays += r.plays;
            count.set(tag, c);
          }
        }
        const rows = [...count.values()].sort((x, y) => y.albums - x.albums || y.plays - x.plays || (x.tag < y.tag ? -1 : 1));
        return {
          ...cap(rows, ctx),
          order: "albums",
          scope: `${rows.length} distinct tags across ${scope.albums} albums (${coverage})`,
          note: "genre and scene words, not moods — Last.fm listeners rarely tag energy directly, so map a mood onto the scenes that carry it",
        };
      }

      const by = ordering(order, {
        played: "t.plays DESC, t.last_played DESC",
        recent: "t.last_played DESC, t.plays DESC",
        oldest: "t.last_played ASC, t.plays DESC",
      });
      const rows = await q(
        env,
        `${base}
         SELECT t.artist, t.album, t.plays, t.first_played, t.last_played, t.tags, t.tag_source
                ${owned ? ", (c.id IS NOT NULL) AS owned_vinyl" : ""}
         FROM t
         ${owned ? `LEFT JOIN t1_collection c ON c.kind = 'vinyl'
                      AND lower(trim(c.creator)) = t.la AND lower(trim(c.title)) = t.lal` : ""}
         ${tagWhere}
         ORDER BY ${by.sql}, t.id
         LIMIT ?`,
        ...binds, ...tagBinds, probe(ctx)
      );
      const out = rows.map((r) => Object.fromEntries(
        Object.entries(r).filter(([k, v]) => v !== null && v !== "" && !(k === "owned_vinyl" && !v))
      ));
      const capped = cap(out, ctx);
      const notes = [capped.note];
      if (wanted.length && scope.untagged) {
        notes.push(`${scope.untagged} of the ${scope.albums} albums in range carry no tags at all and could not match — a record missing here may simply be untagged`);
      }
      if (!out.length && wanted.length) {
        notes.push("no album carries those tags — call with vocabulary:true for the words this record actually uses");
      }
      const note = notes.filter(Boolean).join(" · ");
      return ordered({
        ...capped,
        scope: `${scope.albums} albums, ${scope.plays} plays (${coverage})`,
        ...(note ? { note } : {}),
      }, by);
    },
  },

  unheard: {
    class: "world", domain: "culture", kind: "entity",
    // The pool is the subject; the shelf only subtracts. The stream is already
    // folded in at ingest (what was heard is dropped, artist_plays is counted),
    // so this never touches t0_music. The pool is private (its selection is a
    // description of taste), so every answer is, and nothing here is worth a
    // readsFor split.
    reads: ["t0_album_pool", "t0_music_tag", "t1_collection"],
    description:
      "Records the owner has NOT played, for 'something I haven't heard'. Built from two Last.fm lists: `back_catalog` is the top albums of the acts they play most — unheard records by artists already loved, the safest bet — and `scene` is the top albums of the scenes their listening is densest in, which can reach acts they have never played. Anything already scrobbled or owned on vinyl is removed. Each row carries the same kind of crowd `tags` as `albums` (the album's own, else the artist's, else the scene it was found under; `tag_source` says which) and `artist_plays`, how much they already play that act — 0 means a new artist. Match a mood with `tags` using the words `albums(vocabulary:true)` shows, or call this with vocabulary:true. It does not rank by preference: order='familiar' leads with loved acts, 'unfamiliar' with new ones, 'ranked' with Last.fm's own chart position. Not new releases — that is `releases`.",
    schema: {
      type: "object",
      properties: {
        tags: { type: "string", description: "Comma-separated tags; a record matches if ANY appears in its tags (substring)." },
        artist: { type: "string", description: "One act, matched anywhere in the name." },
        found_via: { type: "string", description: "back_catalog | scene" },
        new_artists: { type: "boolean", description: "Only acts the owner has never played." },
        order: { type: "string", description: "familiar (default, most-played acts first) | unfamiliar (least-played first) | ranked (Last.fm chart position)" },
        vocabulary: { type: "boolean", description: "Return the tags across the pool instead of records. Honours the other filters." },
      },
    },
    async run(env, { tags, artist, found_via, new_artists, order, vocabulary }, ctx) {
      const like = artist ? likeOf(artist) : null;
      const via = ["back_catalog", "scene"].includes(found_via) ? `%${found_via}%` : null;
      const wanted = String(tags ?? "")
        .split(",").map((t) => t.trim().toLowerCase()).filter(Boolean).slice(0, 12);

      // The loader already dropped what was heard, on a loose match that
      // forgives edition suffixes, and counted artist_plays. Re-deriving either
      // from t0_music here is no fresher — D1's stream is written by the same
      // nightly load as the pool — and it cost ~4M row reads a call, enough
      // for two calls to exhaust D1's free daily allowance and fail the nightly.
      // This only drops what is on the shelf.
      const base = `
        WITH q AS (
          SELECT p.artist, p.album, p.found_via, p.scenes, p.rank,
                 CASE WHEN p.tag_status = 'ok' THEN p.tags
                      WHEN tr.status = 'ok' THEN tr.tags
                      WHEN p.scenes <> '' THEN p.scenes END AS tags,
                 CASE WHEN p.tag_status = 'ok' THEN 'album'
                      WHEN tr.status = 'ok' THEN 'artist'
                      WHEN p.scenes <> '' THEN 'scene' END AS tag_source,
                 COALESCE(p.artist_plays, 0) AS artist_plays,
                 p.artist_key || char(31) || p.album_key AS id
          FROM t0_album_pool p
          LEFT JOIN t0_music_tag tr ON tr.artist_key = p.artist_key AND tr.level = 'artist'
          -- NOT IN, not a LEFT JOIN: SQLite cannot index lower(trim(...)), so a
          -- join re-scans the shelf for every pool row (~176k rows read per
          -- evaluation). The list subquery is built once.
          WHERE p.artist_key || char(31) || p.album_key NOT IN (
                  SELECT lower(trim(creator)) || char(31) || lower(trim(title))
                  FROM t1_collection
                  WHERE kind = 'vinyl' AND creator IS NOT NULL AND title IS NOT NULL)
            AND (? IS NULL OR lower(p.artist) LIKE ?)
            AND (? IS NULL OR p.found_via LIKE ?)
        )`;
      const binds = [like, like, via, via];
      const where = [
        ...(new_artists ? ["q.artist_plays = 0"] : []),
        ...(wanted.length ? [`(${wanted.map(() => "q.tags LIKE ?").join(" OR ")})`] : []),
      ];
      const whereSql = where.length ? `WHERE ${where.join(" AND ")}` : "";
      const tagBinds = wanted.map((w) => clipLike(`%${w}%`));

      const [scope] = await q(
        env,
        `${base} SELECT count(*) AS n,
                        sum(q.found_via LIKE '%back_catalog%') AS catalog,
                        sum(q.found_via LIKE '%scene%') AS scene,
                        sum(q.artist_plays = 0) AS new_acts,
                        sum(q.tags IS NULL) AS untagged
                 FROM q`,
        ...binds
      );
      if (!scope?.n) {
        return {
          rows: [], returned_count: 0, has_more: false, scope: "0 unheard records matched",
          note: artist
            ? `no unheard record by anything matching '${artist}' in the pool — the pool holds the top albums of the most-played acts and the densest scenes, so absence means it was never listed, not that nothing exists`
            : "the pool is empty for that filter — it fills nightly from Last.fm",
        };
      }
      const scopeText = `${scope.n} unheard records (${scope.catalog} from loved acts' catalogs, ${scope.scene} from scenes; ${scope.new_acts} by acts never played; ${scope.untagged} untagged)`;

      if (vocabulary) {
        const all = await q(env, `${base} SELECT q.tags FROM q ${whereSql}`, ...binds, ...tagBinds);
        const count = new Map();
        for (const r of all) {
          for (const tag of String(r.tags ?? "").split(",").map((s) => s.trim()).filter(Boolean)) {
            count.set(tag, (count.get(tag) ?? 0) + 1);
          }
        }
        const rows = [...count.entries()].map(([tag, records]) => ({ tag, records }))
          .sort((x, y) => y.records - x.records || (x.tag < y.tag ? -1 : 1));
        return { ...cap(rows, ctx), order: "records", scope: `${rows.length} distinct tags across ${scopeText}` };
      }

      const by = ordering(order, {
        familiar: "q.artist_plays DESC, COALESCE(q.rank, 999) ASC",
        unfamiliar: "q.artist_plays ASC, COALESCE(q.rank, 999) ASC",
        ranked: "COALESCE(q.rank, 999) ASC, q.artist_plays DESC",
      });
      const rows = await q(
        env,
        `${base}
         SELECT q.artist, q.album, q.artist_plays, q.found_via, q.scenes, q.rank, q.tags, q.tag_source
         FROM q ${whereSql}
         ORDER BY ${by.sql}, q.id
         LIMIT ?`,
        ...binds, ...tagBinds, probe(ctx)
      );
      const out = rows.map((r) => Object.fromEntries(
        Object.entries(r).filter(([, v]) => v !== null && v !== "")
      ));
      const capped = cap(out, ctx);
      const notes = [capped.note];
      if (wanted.length && scope.untagged) {
        notes.push(`${scope.untagged} records carry no tags yet and could not match`);
      }
      if (!out.length && wanted.length) {
        notes.push("no unheard record carries those tags — call with vocabulary:true for the words the pool uses");
      }
      const note = notes.filter(Boolean).join(" · ");
      return ordered({ ...capped, scope: scopeText, ...(note ? { note } : {}) }, by);
    },
  },

  agenda: {
    class: "intent", domain: "commitments", kind: "pointer",
    reads: ["t1_item"],
    description:
      "What the owner has committed to and where it stands \u2014 the item spine Kairos schedules from. Four families with different lifecycles: tasks are todo/done, habits carry a streak and a cadence, slots are open or filled, constraints are standing rules. Ask with no arguments for what is live right now.",
    schema: {
      type: "object",
      properties: {
        family: { type: "string", description: "task | habit | slot | constraint" },
        include_done: { type: "boolean", description: "Include finished tasks (default false)." },
      },
    },
    async run(env, { family, include_done }, ctx) {
      // "Live" is family-specific, which is the point of the spine: a habit is
      // never 'todo' and a slot is never 'done'. Filtering on one status
      // vocabulary would silently empty three of the four families.
      const LIVE = "(status IN ('todo','active','open') OR status IS NULL)";
      const where = [];
      const binds = [];
      if (family) { where.push("family = ?"); binds.push(family); }
      if (!include_done) where.push(LIVE);

      const rows = await q(
        env,
        `SELECT family, title, status, streak, cadence, due, pile, est_minutes
         FROM t1_item
         ${where.length ? "WHERE " + where.join(" AND ") : ""}
         ORDER BY family, due IS NULL, due, created DESC, id
         LIMIT ?`,
        ...binds, probe(ctx)
      );

      // Counts alongside, so "3 rows" is never read as "3 items exist".
      const shape = await q(
        env,
        `SELECT family, status, count(*) AS n FROM t1_item GROUP BY family, status ORDER BY family`
      );
      const out = rows.map((r) => {
        const item = { family: r.family, title: r.title, status: r.status };
        if (r.streak) item.streak = r.streak;
        if (r.cadence) item.cadence = r.cadence;
        if (r.due) item.due = r.due;
        if (r.pile) item.pile = r.pile;
        if (r.est_minutes) item.est_minutes = r.est_minutes;
        return item;
      });
      return {
        ...cap(out, ctx),
        shape: shape.map((r) => `${r.family}/${r.status}: ${r.n}`).join(" \u00b7 "),
        // Completion is not available here and never will be \u2014 this surface is
        // read-only (ADR-0006). Saying so stops an assistant offering to tick
        // something off and then silently failing to.
        note: "read-only: items are marked done on the owner's own machine, not through this surface",
      };
    },
  },

  history: {
    class: "revealed", domain: "commitments", kind: "event",
    reads: ["t1_item", "t1_item_event"],
    description:
      "What actually happened to the owner's commitments \u2014 the append-only log behind the item spine. Status changes with dates, so you can see when a habit lapsed or how long a task sat before it moved, rather than only where it stands now.",
    schema: {
      type: "object",
      properties: { title: { type: "string", description: "Match against the item's title." } },
    },
    async run(env, { title }, ctx) {
      const like = title ? likeOf(title) : null;
      const rows = await q(
        env,
        `SELECT e.event, e.to_status, e.date, e.ts, e.ref_kind, e.from_,
                COALESCE(i.title, e.title) AS item
         FROM t1_item_event e
         LEFT JOIN t1_item i ON i.origin_ref = e.item_id OR i.id = e.item_id
         WHERE (? IS NULL OR lower(COALESCE(i.title, e.title)) LIKE ?)
         ORDER BY COALESCE(e.date, e.ts) DESC, e.id
         LIMIT ?`,
        like, like, probe(ctx)
      );
      return cap(rows.map((r) => ({
        item: r.item, event: r.event,
        // from_ -> to_status is the fold: "todo -> done" says more than "done",
        // and it is the only place the previous state survives at all.
        ...(r.from_ ? { from: r.from_ } : {}),
        ...(r.to_status ? { to: r.to_status } : {}),
        when_: r.date || (r.ts ?? "").slice(0, 10),
        ...(r.ref_kind ? { ref_kind: r.ref_kind } : {}),
      })));
    },
  },

  recipes: {
    class: "authored", domain: "table", kind: "text",
    reads: ["t1_recipe"],
    description:
      "For 'what have I cooked' and 'that recipe I made'. A short list of their own write-ups, not a source of new ideas: when asked for meal ideas, use it to learn what they like making and then go beyond it rather than quoting it back. What the owner actually cooks \u2014 recipes they wrote up and published, with their source links. Small and real: these are ones they made and posted, not a recipe database. Newest publication first \u2014 the undated seed templates sort last, behind everything actually written. Pass full:true for the ingredients and steps of the best match.",
    schema: {
      type: "object",
      properties: {
        topic: { type: "string", description: "Match against title, cuisine, or tags." },
        full: { type: "boolean", description: "Return ingredients and steps for one recipe." },
      },
    },
    async run(env, { topic, full }, ctx) {
      const like = topic ? likeOf(topic) : null;
      const match = "(? IS NULL OR lower(title) LIKE ? OR lower(cuisine) LIKE ? OR lower(tags) LIKE ?)";
      // Alphabetical was the one ORDER BY on this surface that ranked by nothing
      // measured, and the zone holds two shapes of row: recipes written up and
      // posted, which carry a publication date, and the synthetic seed templates
      // of ADR-0003, which carry neither a date nor a title. Sorting by title put
      // every untitled template first \u2014 so `full:true` with no topic answered
      // "give me a recipe" with an empty shell. Published first, newest first,
      // seeds after: a date is a fact, and the alphabet is not.
      const RECIPE_ORDER = "created IS NULL, created DESC, title";
      const binds = [like, like, like, like];

      if (full) {
        const rows = await q(
          env,
          `SELECT title, cuisine, time_min, effort, yield_servings, source_url,
                  ingredients, steps
           FROM t1_recipe WHERE ${match} ORDER BY ${RECIPE_ORDER} LIMIT 1`,
          ...binds
        );
        if (!rows.length) return { rows: [], note: "no recipe matched" };
        const r = rows[0];
        // Both columns are JSON on the wire \u2014 D1 has no list type \u2014 so parse
        // here rather than handing a reader a string that only looks like data.
        const parse = (v) => { try { return JSON.parse(v || "[]"); } catch { return []; } };
        return cap([{ ...r, ingredients: parse(r.ingredients), steps: parse(r.steps) }], ctx);
      }

      const rows = await q(
        env,
        `SELECT title, cuisine, time_min, effort, yield_servings, source_url,
                substr(created,1,10) AS published
         FROM t1_recipe WHERE ${match} ORDER BY ${RECIPE_ORDER}, id LIMIT ?`,
        ...binds, probe(ctx)
      );
      return ordered(cap(rows, ctx), { order: "recent" });
    },
  },
  drafts: {
    class: "authored", domain: "mind", kind: "text",
    reads: ["t1_draft"],
    description:
      "Longform pieces the owner is in the middle of writing \u2014 the state between a private note and a published post. Ask with no arguments for everything open, oldest-touched last. `stale_days` finds the ones that have gone cold, which is the question a writer cannot answer about themselves. Pass full:true for the whole text of one.",
    schema: {
      type: "object",
      properties: {
        topic: { type: "string", description: "Match against title or text." },
        stale_days: { type: "number", description: "Only drafts untouched for at least this many days." },
        full: { type: "boolean", description: "Return the entire text of the best match." },
      },
    },
    async run(env, { topic, stale_days, full }, ctx) {
      const like = topic ? likeOf(topic) : null;
      const match = "(? IS NULL OR lower(title) LIKE ? OR lower(body) LIKE ?)";
      const stale = "(? IS NULL OR julianday('now') - julianday(modified) >= ?)";
      const binds = [like, like, like, stale_days ?? null, stale_days ?? 0];

      if (full) {
        const rows = await q(
          env,
          `SELECT title, slug, description, started, modified, words, state, body
           FROM t1_draft WHERE ${match} AND ${stale} ORDER BY modified DESC LIMIT 1`,
          ...binds
        );
        if (!rows.length) return { rows: [], note: "no draft matched" };
        const d = rows[0];
        const envelope = JSON.stringify({ ...d, body: "", note: "" }).length;
        const budget = MAX_BYTES - envelope - 200;
        const clipped = (d.body ?? "").length > budget;
        return {
          rows: [{ ...d, body: clipped ? d.body.slice(0, budget) : d.body }],
          ...(clipped ? { note: `body truncated to ${budget} of ${d.body.length} chars` } : {}),
        };
      }

      const rows = await q(
        env,
        `SELECT title, slug, description, started, modified, words, state,
                CAST(julianday('now') - julianday(modified) AS INTEGER) AS days_since_touched
         FROM t1_draft WHERE ${match} AND ${stale} ORDER BY modified DESC, id LIMIT ?`,
        ...binds, probe(ctx)
      );
      if (!rows.length) {
        return {
          rows: [],
          // An empty answer here has two very different meanings and the caller
          // cannot tell them apart, so say which one it is.
          note: topic || stale_days
            ? "nothing matched — there may still be other drafts open"
            : "no drafts are in progress right now",
        };
      }
      return cap(rows, ctx);
    },
  },
  medium: {
    class: "lens", domain: "*", kind: "mixed",
    reads: [
      "t0_anime",
      "t0_beer",
      "t0_book",
      "t0_film",
      "t0_music",
      "t0_tv",
      "t1_collection",
      "t1_film_review",
      "t1_verdicts",
      "t1_visits",
    ],
    description:
      "Everything about one medium in a single call: how much of it the owner consumes, how they rate it ON ITS OWN SCALE, what they own, and what they have written about it. Answering 'what are they like about film' otherwise takes four calls to four tools, and an assistant has to know all four exist.",
    schema: {
      type: "object",
      properties: {
        name: { type: "string", description: "film | book | tv | anime | music | beer | restaurant" },
      },
    },
    async run(env, { name }, ctx) {
      // Shelf-aware, like `consumption`: t0_book is the whole Goodreads library
      // and 436 of its rows are to-read, so an unfiltered count reports 920
      // books read when the number is 443.
      const M = {
        // Dropped films (ADR-0043) are counted apart, like a to-read shelf.
        film:  { table: "t0_film",   unit: "films",      verdicts: "films", where: "WHERE status <> 'dropped'",
                 rate: { col: "rating",       scale: "0-5",  label: "title",      url: "origin_ref" },
                 owns: "dvd", reviews: true },
        book:  { table: "t0_book",   unit: "books read", verdicts: "books", where: "WHERE shelf = 'read'",
                 rate: { col: "my_rating",    scale: "0-5",  label: "title",
                         where: "AND shelf IN ('read','partly-read')" } },
        tv:    { table: "t0_tv",     unit: "shows",      verdicts: "tv" },
        // Shelf-aware for the same reason `book` is: a MAL list is a queue as
        // well as a history, and plan-to-watch entries have been watched
        // exactly as much as a to-read book has been read.
        anime: { table: "t0_anime",  unit: "titles watched or watching",
                 where: "WHERE status <> 'plan_to_watch'",
                 rate: { col: "score", scale: "1-10", label: "title", url: "url" } },
        music: { table: "t0_music",  unit: "scrobbles",  verdicts: "music", owns: "vinyl",
                 total: MUSIC_TOTAL },
        beer:  { table: "t0_beer",   unit: "check-ins",
                 rate: { col: "rating_score", scale: "0-5",  label: "beer_name", extra: BEER_META } },
        restaurant: { table: "t1_visits", unit: "visits",
                 rate: { col: "rating",       scale: "0-10", label: "restaurant" }, calibrated: true },
      };

      // How many rows a medium has, or null if this instance does not hold it.
      //
      // Not defensive garnish: the map above is the ENGINE's list of media and
      // an instance holds whichever zones it has ingested. A medium nobody has
      // a zone for used to take the whole tool down inside D1 — including the
      // directory call, which is the one an assistant makes first — and "no
      // such table" is the only error a bare count over a fixed name can raise.
      // A medium this record does not hold is simply not in the directory.
      const countOf = async (d) => {
        const rows = await q(env, d.total ?? `SELECT count(*) AS n, max(substr(created,1,10)) AS last_logged
                                   FROM ${d.table} ${d.where ?? ""}`).catch(() => null);
        return rows?.[0] ?? null;
      };

      const directory = async (missing) => {
        const out = [];
        for (const [k, d] of Object.entries(M)) {
          const base = await countOf(d);
          if (base) out.push({ medium: k, unit: d.unit, total: base.n ?? 0 });
        }
        return {
          ...cap(out, ctx),
          note: missing
            ? `no medium called '${missing}' here — ask for one of these`
            : "ask for one by name to get ratings, what is owned, and what was written about it",
        };
      };

      // No name: the directory, so an assistant can pick one rather than guess a
      // label. Cheaper than returning six full profiles and blowing the cap.
      if (!name || !M[name]) return directory(name);

      const d = M[name];
      const base = await countOf(d);
      // Named, known to the engine, absent from this record. Same answer as an
      // unknown name, because from the caller's side it is the same fact.
      if (!base) return directory(name);
      const rec = { medium: name, consumed: base.n ?? 0, unit: d.unit,
                    last_logged: base.last_logged ?? null };

      if (name === "tv") {
        const [e] = await q(env, `SELECT sum(episodes_watched) AS n FROM t0_tv`);
        rec.episodes_watched = e?.n ?? null;
      }
      if (name === "anime") {
        // The shape of a MAL list is its status column — how much is finished,
        // how much was abandoned, how much is queued. Returning a bare total
        // for a zone that holds all four states says almost nothing.
        const st = await q(
          env,
          `SELECT status AS status, count(*) AS n FROM t0_anime
           WHERE status <> '' GROUP BY status ORDER BY n DESC, status`
        );
        // by_status counts the WHOLE list, queue included; `consumed` above
        // does not. Both are wanted and they are different numbers, so the
        // queue is also stated on its own, the way `book` states its to-read
        // shelf — read off the breakdown rather than counted a second time.
        if (st.length) rec.by_status = Object.fromEntries(st.map((r) => [r.status, r.n]));
        rec.plan_to_watch = rec.by_status?.plan_to_watch ?? 0;
      }
      if (name === "beer") {
        // Two counts and the gap between them, because the gap is the fact. The
        // owner drinks 1,947 distinct beers across 1,964 check-ins: novelty is
        // the point, and a return is rare enough to say more than a single 5.
        // It was derivable by subtracting one number from another, and so it was
        // never derived.
        const [b] = await q(
          env,
          `SELECT count(*) AS distinct_beers, sum(CASE WHEN n > 1 THEN 1 ELSE 0 END) AS repeated
           FROM (SELECT count(*) AS n FROM t0_beer GROUP BY lower(beer_name))`
        );
        rec.distinct_beers = b?.distinct_beers ?? null;
        rec.repeat_count = b?.repeated ?? 0;
      }
      if (name === "book") {
        const [b] = await q(env, `SELECT count(*) AS n FROM t0_book WHERE shelf = 'to-read'`);
        rec.shelved_to_read = b?.n ?? 0;
      }
      if (name === "film") {
        const [f] = await q(env, `SELECT count(*) AS n FROM t0_film WHERE status = 'dropped'`);
        rec.dropped = f?.n ?? 0;
      }

      if (d.rate) {
        const r = d.rate;
        const cast = `CAST(${r.col} AS REAL)`;
        const filter = `WHERE ${r.col} IS NOT NULL AND ${cast} > 0 ${r.where ?? ""}`;
        const [agg] = await q(
          env,
          `SELECT count(*) AS n, round(avg(${cast}), 2) AS average, max(${cast}) AS highest
           FROM ${d.table} ${filter}`
        );
        const urlCol = r.url ? `${r.url} AS url,` : "";
        const top = (await q(
          env,
          `SELECT ${r.label} AS label, ${cast} AS rating, ${urlCol}
                  substr(created,1,10) AS when_${selectMeta(r.extra)}
           FROM ${d.table} ${filter}
           ORDER BY ${cast} DESC, created DESC, id LIMIT 3`
        )).map((row) => withMeta(row, r.extra));
        // The scale rides with the numbers, always. A bare 9.5 next to a bare
        // 4.5 invites the reader to rank them, and they are not on the same axis.
        rec.rated = { n: agg?.n ?? 0, scale: r.scale, average: agg?.average ?? null,
                      highest: agg?.highest ?? null, top };
      }

      const written = {};
      if (d.verdicts) {
        const [v] = await q(env, `SELECT count(*) AS n FROM t1_verdicts WHERE kind = ?`, d.verdicts);
        written.verdicts = v?.n ?? 0;
      }
      if (d.reviews) {
        const [rv] = await q(env, `SELECT count(*) AS n FROM t1_film_review`);
        written.reviews = rv?.n ?? 0;
      }
      if (Object.keys(written).length) rec.written = written;

      if (d.owns) {
        const [o] = await q(env, `SELECT count(*) AS n FROM t1_collection WHERE kind = ?`, d.owns);
        rec.owns = { [d.owns]: o?.n ?? 0 };
      }

      const notes = [];
      // Calibration is not decoration here: the dining median is 8.1, so an 8
      // read against a 0-10 scale looks like praise and is not.
      if (d.calibrated) notes.push("the owner's 0-10 dining scale runs high — call taste_summary(kind:'dining') before reading any of these numbers as praise");
      if (name === "beer") {
        notes.push(BEER_CALIBRATION_POINTER);
        notes.push(
          `${rec.repeat_count} of those beers were drunk more than once — `
          + `facets(medium:'beer', by:'beer', min_n:2) is that list, and `
          + `facets(medium:'beer', by:'family') is what the taste is made of`
        );
      }
      if (name === "film") notes.push(WATCH_GAP);
      if (name === "anime") notes.push(COUNT_GAP);
      if (!d.rate) {
        // The one place this sentence was wrong. Trakt carries no ratings, so
        // "he does not rate television" was true of the SOURCE and false of
        // him — the anime half of the same medium is rated item by item, and an
        // assistant told otherwise stopped looking.
        const rated = name === "tv" ? await countOf(M.anime) : null;
        notes.push(
          rated?.n
            ? "Trakt carries no ratings, so the television counts are the whole of what it says \u2014 but the anime half of the same medium is scored title by title: ask medium(name:'anime') or ratings(medium:'anime'), and `watching` for how far through each show they got"
            : `the owner does not rate ${name} item by item — the counts are the record`);
      }

      return { rows: [rec], ...(notes.length ? { note: notes.join(" · ") } : {}) };
    },
  },

  consumption: {
    class: "revealed", domain: "*", kind: "event",
    reads: ["t0_beer", "t0_book", "t0_film", "t0_music", "t0_tv"],
    // Named medium, single zone. Unnamed, it aggregates across all of them and
    // is as private as the least public — which is the correct answer for a row
    // that mixes them.
    readsFor: ({ medium }) => ({
      music: ["t0_music"], books: ["t0_book"], films: ["t0_film"],
      beer: ["t0_beer"], tv: ["t0_tv"],
    })[medium] ?? ["t0_beer", "t0_book", "t0_film", "t0_music", "t0_tv"],
    description:
      "Counts and freshness only, NO titles. Use it for 'how much do I read, watch or listen' and 'how current is the record'. For 'what am I reading or watching', 'have I seen X' or 'what should I pick', go to `medium`, `ratings`, `watching` or `backlog` instead. Shape and recency of what the owner consumes, per medium: how much, and how current the record is. Returns aggregates, not a list of titles.",
    schema: {
      type: "object",
      properties: { medium: { type: "string", description: "music | books | films | beer" } },
    },
    async run(env, { medium }, ctx) {
      // t0_book is the whole Goodreads library, not a reading log: 436 of its
      // rows are to-read and 38 partly-read, and `created` falls back to
      // date_added, so a shelved book looks consumed. Reporting one total said
      // 920 books were read when the number is 443.
      const T = {
        music: { table: "t0_music", where: "", total: MUSIC_TOTAL },
        books: { table: "t0_book",  where: "WHERE shelf = 'read'" },
        // Dropped films (ADR-0043) are not consumed; they are counted apart.
        films: { table: "t0_film",  where: "WHERE status <> 'dropped'" },
        tv:    { table: "t0_tv",    where: "" },
        beer:  { table: "t0_beer",  where: "" },
      };
      const picked = medium ? { [medium]: T[medium] } : T;
      const out = [];
      for (const [name, d] of Object.entries(picked)) {
        if (!d) continue;
        const [row] = await q(
          env,
          d.total ?? `SELECT count(*) AS n, max(substr(created,1,10)) AS last_logged
           FROM ${d.table} ${d.where}`
        );
        const rec = { medium: name, total: row?.n ?? 0, last_logged: row?.last_logged ?? null };
        // Beer rows are check-ins, not distinct beers.
        if (name === "tv") {
          // Shows and episodes are different questions: 358 shows is what is
          // watched, 7,719 episodes is how much.
          const [e] = await q(env, `SELECT sum(episodes_watched) AS n FROM t0_tv`);
          rec.total_label = "shows";
          rec.episodes_watched = e?.n ?? null;
        }
        if (name === "beer") {
          // The same two numbers `medium` returns, from the same query, because
          // two tools that report the beer shelf and disagree about it is worse
          // than either of them being absent.
          const [b] = await q(
            env,
            `SELECT count(*) AS distinct_beers, sum(CASE WHEN c > 1 THEN 1 ELSE 0 END) AS repeated
             FROM (SELECT count(*) AS c FROM t0_beer GROUP BY lower(beer_name))`
          );
          rec.distinct_beers = b?.distinct_beers ?? null;
          rec.repeat_count = b?.repeated ?? 0;
          rec.total_label = "check-ins";
        }
        if (name === "films") {
          const [f] = await q(env, `SELECT count(*) AS n FROM t0_film WHERE status = 'dropped'`);
          rec.total_label = "watched";
          rec.dropped = f?.n ?? 0;
        }
        if (name === "books") {
          const [b] = await q(env, `SELECT count(*) AS n FROM t0_book WHERE shelf = 'to-read'`);
          rec.total_label = "finished";
          rec.to_read_backlog = b?.n ?? 0;
        }
        out.push(rec);
      }
      return cap(out, ctx);
    },
  },

  posts: {
    class: "authored", domain: "mind", kind: "text",
    reads: ["t1_post"],
    description:
      "The owner's published blog — articles, essays, lists, project write-ups — as opposed to the private notes behind them. Searches by meaning and returns each post's live URL. Pass full:true for the entire text of the best match.",
    schema: {
      type: "object",
      properties: {
        topic: { type: "string", description: "A topic, question, or phrase." },
        kind: {
          type: "string",
          description: "article | essay | notes | list | project | stub | recipe",
        },
        full: { type: "boolean", description: "Return one whole post instead of a list." },
      },
      required: ["topic"],
    },
    async run(env, { topic, kind, full }, ctx) {
      if (full) {
        return readOne(env, {
          topic, kind: "post", table: "t1_post", key: "slug", missing: "post",
          select: "title, url, published, kind, words, body",
          onClip: (r, kept, total) =>
            `body truncated to ${kept} of ${total} chars — the whole post is public at ${r.url}`,
        });
      }
      // Over-fetch, then filter: the vector index carries no post kind, so a
      // kind filter applied after the search would return 3 rows out of 20 and
      // look like the blog is empty on that kind.
      const hits = await search(env, topic, { k: kind ? 60 : probe(ctx), kind: "post" });
      if (!hits.length) return { rows: [], note: "nothing on the blog matched" };

      const slugs = hits.map((h) => h.ref).filter(Boolean);
      if (!slugs.length) return { rows: [], note: "nothing on the blog matched" };

      const meta = new Map();
      for (const r of await q(
        env,
        `SELECT slug, title, description, kind, published, url, words
         FROM t1_post WHERE slug IN (${slugs.map(() => "?").join(",")})`,
        ...slugs
      )) meta.set(r.slug, r);

      const rows = [];
      for (const h of hits) {
        const m = meta.get(h.ref);
        if (!m) continue;
        if (kind && (m.kind || "").toLowerCase() !== kind.toLowerCase()) continue;
        rows.push({
          title: m.title, url: m.url, published: m.published,
          kind: m.kind, words: m.words, description: m.description, score: h.score,
        });
      }
      if (!rows.length) return { rows: [], note: `matched posts, but none of kind '${kind}'` };
      return cap(rows, ctx);
    },
  },

  events: {
    class: "world", domain: "world", kind: "entity",
    reads: ["t0_event"],
    description:
      "Upcoming DC events the owner could actually go to \u2014 a live pool merged from eight sources (library, theatre, improv, cinema, parties, music venues). Recurring series are collapsed to their next date, and no single source is allowed to dominate the answer. Filter by a topic word or free-only; pair with `taste_profile` for the venues and orgs they rate.",
    schema: {
      type: "object",
      properties: {
        topic: { type: "string", description: "Match against title, venue or description." },
        from: { type: "string", description: "ISO date. Defaults to today; never volunteers the past." },
        to: { type: "string", description: "ISO date, inclusive." },
        free: { type: "boolean", description: "Only free events." },
      },
    },
    async run(env, { topic, free, from, to }, ctx) {
      const like = topic ? likeOf(topic) : null;
      // Two corrections to "ORDER BY start LIMIT 20":
      //
      // Recurring programming swamps everything. The library alone contributes
      // 500 of ~1,040 rows, and they are repeats: Family Story Time appears 39
      // times, Baby Lap Time 16. Collapsing a series to its next occurrence
      // (with a count) says the same thing in one row.
      //
      // Even collapsed, ordering purely by date let the largest feed take half
      // the answer regardless of relevance. Round-robin by source so a week of
      // library sessions cannot crowd out the cinema and the venues \u2014 pool
      // composition should not decide what gets shown.
      const rows = await q(
        env,
        `WITH f AS (
           SELECT title, feed, venue, location, free, url, start
           FROM t0_event
           -- Window, not just a floor. from- defaults to today so the tool
           -- never volunteers the past unasked, but an explicit past window is
           -- honoured literally and simply returns nothing rather than
           -- silently answering about the future instead.
           WHERE substr(start, 1, 10) >= COALESCE(?, date('now'))
             AND (? IS NULL OR substr(start, 1, 10) <= ?)
             AND (? IS NULL OR lower(title) LIKE ? OR lower(COALESCE(venue,'')) LIKE ?
                            OR lower(COALESCE(description,'')) LIKE ?)
             AND (? IS NULL OR free = 1)
         ), agg AS (
           -- Grouped by title alone, not (title, venue). Once branches became
           -- distinct venues, "Family Story Time" ran at six of them and took
           -- six of twenty slots. One row per distinct programme.
           SELECT title, feed, min(start) AS soonest, count(*) AS occurrences,
                  count(DISTINCT venue) AS venues,
                  min(free) AS free_min, max(free) AS free_max
           FROM f GROUP BY title, feed
         ), instance AS (
           -- The soonest OCCURRENCE, carried whole. min(venue)/min(url) per
           -- column looked equivalent and is not: min of a string is
           -- lexicographic, so a collapsed row showed one occurrence's date
           -- beside another occurrence's link — 16 of 117 upcoming series, and
           -- the link is the half a reader acts on.
           SELECT f.title, f.feed, f.venue, f.location, f.url, f.free, f.start,
                  row_number() OVER (PARTITION BY f.title, f.feed
                                     ORDER BY f.start, f.url) AS pick
           FROM f JOIN agg a ON a.title = f.title AND a.feed = f.feed
                            AND f.start = a.soonest
         ), series AS (
           SELECT i.title, i.feed, i.start, i.venue, i.location, i.url, i.free,
                  a.occurrences, a.venues, a.free_min, a.free_max
           FROM instance i JOIN agg a ON a.title = i.title AND a.feed = i.feed
           WHERE i.pick = 1
         ), ranked AS (
           -- Even collapsed, ordering purely by date let the largest feed take
           -- half the answer regardless of relevance. Round-robin by source so
           -- a week of library sessions cannot crowd out the cinema.
           SELECT *, row_number() OVER (PARTITION BY feed ORDER BY start) AS rn
           FROM series
         )
         SELECT title, start, venue, location, free, url, feed,
                CASE WHEN occurrences > 1 THEN occurrences END AS occurrences,
                CASE WHEN venues > 1 THEN venues END AS venues,
                -- free describes the instance shown, so say when the rest of
                -- the series disagrees rather than reporting max(free) and
                -- sending the reader to a paid night expecting a free one.
                CASE WHEN free_min <> free_max THEN 1 END AS price_varies
         FROM ranked WHERE rn <= 4
         ORDER BY start, url
         LIMIT ?`,
        from ?? null, to ?? null, to ?? null,
        like, like, like, like, free ? 1 : null, probe(ctx)
      );
      return cap(rows, ctx);
    },
  },

  releases: {
    class: "world", domain: "culture", kind: "entity",
    reads: ["t0_release", "t0_music", "t1_collection"],
    description:
      "For 'what's new in the scenes I like' and 'new records from <scene>'. Records that came out lately in the scenes the owner listens to, with what they have NOT already heard removed. This is the one tool that can surface an artist with no listeners yet: the pool is crawled by SCENE — a tag, a label roster, a critic's byline, whichever the instance uses — rather than by similarity to what they already play, so it reaches releases a `getSimilar` recommendation structurally cannot. It does NOT rank by preference and will not tell you what they would like \u2014 it attaches the measured facts (their lifetime plays of that artist, whether they own anything by it, how many scenes surfaced it) and leaves the judgement to you. order='unfamiliar' is the discovery axis; order='familiar' is new work by artists already in heavy rotation.",
    schema: {
      type: "object",
      properties: {
        topic: { type: "string", description: "Match against artist, title or label." },
        scene: { type: "string", description: "One scene tag, e.g. 'digicore' or 'post-hardcore'." },
        since: { type: "string", description: "ISO date. Only records released on or after it." },
        include_heard: {
          type: "boolean",
          description: "Keep records they have already scrobbled or own. Off by default; the count removed is reported either way.",
        },
        order: {
          type: "string",
          description: "recent (default) | unfamiliar (fewest plays of that artist first) | familiar (most) | spread (surfaced under the most scenes)",
        },
      },
    },
    async run(env, { topic, scene, since, include_heard, order }, ctx) {
      const by = ordering(order, {
        // Every axis ends on `url`, which is the only unique column in the
        // pool: two labels can announce the same artist and title on the same
        // day, and without a final key those tie and SQLite is free to return
        // them in either order. import.sh DROPs and re-INSERTs this table on
        // every publish, so "either order" changes under a caller who asked
        // the same question twice. criticism has ended its axes this way from
        // the start; this one had not.
        recent: "release_date DESC, artist, title, url",
        unfamiliar: "plays ASC, release_date DESC, artist, title, url",
        familiar: "plays DESC, release_date DESC, artist, title, url",
        spread: "scene_count DESC, listings DESC, release_date DESC, artist, title, url",
      });
      const like = topic ? likeOf(topic) : null;
      const inScene = scene ? likeOf(scene) : null;
      const share = topic || scene ? 1000 : 3;

      // Aggregated once and joined, never correlated per row: t0_music is 40k
      // scrobbles and the pool is thousands of releases, so a subquery per
      // candidate is a table scan per candidate.
      const POOL = `
        WITH plays AS (
          SELECT lower(artist) AS a, count(*) AS n FROM t0_music GROUP BY 1
        ), heard AS (
          SELECT DISTINCT lower(artist) AS a, lower(COALESCE(album,'')) AS t FROM t0_music
        ), owns AS (
          SELECT DISTINCT lower(COALESCE(creator,'')) AS a, lower(COALESCE(title,'')) AS t
          FROM t1_collection
        ), pool AS (
          SELECT r.artist, r.title, r.release_date, r.url, r.label, r.scenes,
                 r.scene_count, r.listings, r.mb_status,
                 COALESCE(p.n, 0) AS plays,
                 (h.t IS NOT NULL) AS scrobbled, (o.t IS NOT NULL) AS owned
          FROM t0_release r
          LEFT JOIN plays p ON p.a = lower(r.artist)
          LEFT JOIN heard h ON h.a = lower(r.artist) AND h.t = lower(r.title)
          LEFT JOIN owns  o ON o.a = lower(r.artist) AND o.t = lower(r.title)
          WHERE (? IS NULL OR r.release_date >= ?)
            AND (? IS NULL OR lower(r.scenes) LIKE ?)
            AND (? IS NULL OR lower(r.artist) LIKE ? OR lower(r.title) LIKE ?
                           OR lower(COALESCE(r.label,'')) LIKE ?)
        )`;
      const binds = [since ?? null, since ?? null, inScene, inScene, like, like, like, like];

      const rows = await q(
        env,
        `${POOL}, kept AS (
           SELECT * FROM pool WHERE ? = 1 OR (scrobbled = 0 AND owned = 0)
         ), ranked AS (
           -- Round-robin on the FIRST scene that surfaced a record, so one busy
           -- tag cannot take the whole answer. Lifted for a filtered query, where
           -- capping per scene would hide matches for the sole reason that they
           -- share a tag.
           SELECT *, row_number() OVER (
             PARTITION BY substr(scenes, 1, instr(scenes || ',', ',') - 1)
             ORDER BY ${by.sql}) AS rn
           FROM kept
         )
         SELECT artist, title, release_date, url, label, scenes, mb_status,
                plays,
                CASE WHEN owned = 1 THEN 1 END AS owned,
                CASE WHEN scene_count > 1 THEN scene_count END AS scenes_hit
         FROM ranked WHERE rn <= ?
         ORDER BY ${by.sql}
         LIMIT ?`,
        ...binds, include_heard ? 1 : 0, share, probe(ctx)
      );

      // The exclusion is the point of this tool, so it is stated rather than
      // performed silently: an answer that dropped forty records he has already
      // worn out is a different answer from one that had forty fewer candidates.
      const [{ n: removed }] = await q(
        env, `${POOL} SELECT count(*) AS n FROM pool WHERE scrobbled = 1 OR owned = 1`, ...binds);

      const notes = [POOL_GAP];
      if (!include_heard && removed) notes.push(`${removed} already heard or owned, removed`);
      if (!rows.length) {
        const [{ n }] = await q(env, `SELECT count(*) AS n FROM t0_release`);
        return {
          rows: [], returned_count: 0, has_more: false, order: by.order,
          note: [n ? `nothing in ${n} candidates matched` : "the release pool is empty — no crawl has landed yet",
                 ...notes].join(" \u00b7 "),
        };
      }
      const out = ordered(cap(rows, ctx), by);
      return { ...out, note: [out.note, ...notes].filter(Boolean).join(" \u00b7 ") };
    },
  },

  // The film half of the candidate pool. `releases` answers "what exists";
  // this answers the sharper "what can they press play on tonight" — a
  // streaming catalogue, crawled whole by the instance, with what they have
  // already watched removed. Which service and which country are instance
  // facts; the engine only knows the rows carry `service` and `region`.
  streaming: {
    class: "world", domain: "culture", kind: "entity",
    reads: ["t0_film_offer", "t0_film"],
    description:
      "Films the owner can stream RIGHT NOW on a service they subscribe to, with what they have already watched removed. Taste-blind: the pool is the service's whole catalogue for their country, not films chosen for resembling ones they rated, so it reaches what a similarity recommender cannot — and it does NOT rank by preference. It attaches the facts a caller ranks on (the service's audience rating and count, critic score, runtime, days until it leaves) and leaves the judgement to you; pair with `ratings`/`taste_profile` for what they like. order='leaving' is the use-it-or-lose-it axis.",
    schema: {
      type: "object",
      properties: {
        topic: { type: "string", description: "Match against title, director or synopsis." },
        genre: { type: "string", description: "One genre word, e.g. 'documentary' or 'horror'." },
        country: { type: "string", description: "Production country, e.g. 'japan'." },
        from_year: { type: "number", description: "Released in or after this year." },
        to_year: { type: "number", description: "Released in or before this year." },
        max_minutes: { type: "number", description: "Runtime ceiling — 'something under two hours'." },
        leaving_within: { type: "number", description: "Only films whose availability ends within N days." },
        kind: {
          type: "string",
          description: "film (default) | episode | any. Services list series episodes as titles of their own ('Pilot', 'Part 1'); they are left out unless asked for, and an episode row names its series.",
        },
        include_watched: {
          type: "boolean",
          description: "Keep films already in their watch record. Off by default; the count removed is reported either way.",
        },
        order: {
          type: "string",
          description: "rated (default: audience rating, weighted toward films many have rated) | leaving (soonest to go first) | new (most recently added) | critic | popular | oldest (release year ascending)",
        },
      },
    },
    async run(env, args, ctx) {
      const { topic, genre, country, from_year, to_year, max_minutes, leaving_within, include_watched, order } = args;
      const want = String(args.kind ?? "film").toLowerCase();
      const k = ["film", "episode", "any"].includes(want) ? want : "film";
      const by = ordering(order, {
        // A 9.1 from 12 ratings is noise; shrink toward 7 by rating count
        // (a Bayesian average) so the default top of the pool is trustworthy.
        rated: "score DESC, title, url",
        leaving: "leaves_sort ASC, score DESC, title, url",
        new: "available_at DESC, title, url",
        critic: "critic_sort DESC, score DESC, title, url",
        popular: "popularity DESC, title, url",
        oldest: "year_sort ASC, title, url",
      });
      const like = topic ? likeOf(topic) : null;
      const g = genre ? likeOf(genre) : null;
      const c = country ? likeOf(country) : null;
      const num = (x) => (typeof x === "number" && Number.isFinite(x) ? x : null);
      const [fy, ty, mm, lw] = [num(from_year), num(to_year), num(max_minutes), num(leaving_within)];
      const POOL = `
        WITH watched AS (
          SELECT DISTINCT lower(trim(title)) AS t, CAST(year AS INTEGER) AS y FROM t0_film
        ), pool AS (
          SELECT o.title, o.kind, o.series, o.episode, o.year, o.directors, o.genres, o.countries, o.language,
                 o.minutes, o.rating, o.ratings, o.critic, o.popularity, o.url,
                 o.service, o.available_at, o.synopsis,
                 -- a far-future end date is the service's "permanent"; only a
                 -- real departure is worth a number
                 CASE WHEN o.ends_at IS NOT NULL
                       AND julianday(o.ends_at) - julianday('now') < 1825
                      THEN CAST(julianday(o.ends_at) - julianday('now') AS INTEGER) END AS leaves_in,
                 (COALESCE(o.rating, 0) * COALESCE(o.ratings, 0) + 7.0 * 200)
                   / (COALESCE(o.ratings, 0) + 200) AS score,
                 EXISTS (
                   SELECT 1 FROM watched w
                   WHERE (w.t = lower(trim(o.title)) OR w.t = lower(trim(COALESCE(o.original_title, ''))))
                     AND (w.y IS NULL OR o.year IS NULL OR abs(w.y - o.year) <= 1)
                 ) AS seen
          FROM t0_film_offer o
          WHERE (o.ends_at IS NULL OR julianday(o.ends_at) > julianday('now'))
            AND (? = 'any' OR COALESCE(o.kind, 'film') = ?)
            AND (? IS NULL OR lower(o.title) LIKE ? OR lower(COALESCE(o.directors, '')) LIKE ?
                           OR lower(COALESCE(o.series, '')) LIKE ?
                           OR lower(COALESCE(o.synopsis, '')) LIKE ?
                           OR lower(COALESCE(o.original_title, '')) LIKE ?)
            AND (? IS NULL OR lower(COALESCE(o.genres, '')) LIKE ?)
            AND (? IS NULL OR lower(COALESCE(o.countries, '')) LIKE ?)
            AND (? IS NULL OR o.year >= ?)
            AND (? IS NULL OR o.year <= ?)
            AND (? IS NULL OR o.minutes <= ?)
        )`;
      const binds = [k, k, like, like, like, like, like, like, g, g, c, c, fy, fy, ty, ty, mm, mm];
      const rows = await q(
        env,
        `${POOL}, kept AS (
           SELECT *, COALESCE(leaves_in, 1000000) AS leaves_sort,
                  COALESCE(critic, -1) AS critic_sort, COALESCE(year, 0) AS year_sort
           FROM pool
           WHERE (? = 1 OR seen = 0)
             AND (? IS NULL OR leaves_in <= ?)
         )
         SELECT title,
                CASE WHEN kind = 'episode' THEN series END AS series,
                CASE WHEN kind = 'episode' THEN episode END AS episode,
                year, directors, genres, minutes,
                round(rating, 1) AS rating, ratings,
                CASE WHEN critic IS NOT NULL THEN round(critic, 1) END AS critic_of_5,
                countries, language, leaves_in AS leaves_in_days,
                substr(available_at, 1, 10) AS added, service, url,
                substr(synopsis, 1, 280) AS synopsis,
                CASE WHEN seen = 1 THEN 1 END AS watched
         FROM kept
         ORDER BY ${by.sql}
         LIMIT ?`,
        ...binds, include_watched ? 1 : 0, lw, lw, probe(ctx)
      );
      const [{ n: removed }] = await q(env, `${POOL} SELECT count(*) AS n FROM pool WHERE seen = 1`, ...binds);
      const notes = [];
      if (!include_watched && removed) notes.push(`${removed} already watched, removed`);
      if (!rows.length) {
        const [{ n }] = await q(env, `SELECT count(*) AS n FROM t0_film_offer`);
        return {
          rows: [], returned_count: 0, has_more: false, order: by.order,
          note: [n ? `nothing in ${n} streamable films matched` : "the film pool is empty — no catalogue has landed yet",
                 ...notes].join(" · "),
        };
      }
      const out = ordered(cap(rows, ctx), by);
      return { ...out, note: [out.note, ...notes].filter(Boolean).join(" · ") };
    },
  },

  // The empty cell ADR-0015's grid left in `culture`: every culture tool reads
  // something he did or owns, and nothing said what the world was saying about
  // any of it. `events` was the only `class: "world"` tool on the surface.
  criticism: {
    class: "world", domain: "culture", kind: "text",
    reads: ["t0_criticism"],
    description:
      "For 'what's being written about <scene or artist>' and 'what's happening in a scene right now'. Pair it with `releases` for what came out of that scene. What the music press is publishing \u2014 titles, bylines, dates and the outlet's own blurb, from the underground outlets the owner follows, with the link to the piece. SOMEBODY ELSE'S WRITING, never his: quote it as the outlet's, and answer with the link rather than a paraphrase. Use it for what is being said about a scene or an artist right now, which is the one thing this record cannot answer from his own consumption. Pair with `taste` for whether he already plays what is being written about.",
    schema: {
      type: "object",
      properties: {
        topic: { type: "string", description: "Match against the headline, blurb, tags or byline." },
        outlet: { type: "string", description: "One outlet, by name or slug (e.g. 'no-bells')." },
        since: { type: "string", description: "ISO date. Only pieces published on or after it." },
        order: { type: "string", description: "recent (default) | oldest." },
      },
    },
    async run(env, { topic, outlet, since, order }, ctx) {
      const by = ordering(order, {
        recent: "published DESC, url",
        oldest: "published ASC, url",
      });
      const like = topic ? likeOf(topic) : null;
      const who = outlet ? outlet.toLowerCase() : null;

      // Round-robin by outlet, so a daily reviewer cannot fill an answer a
      // weekly essayist should be in \u2014 the same rule `events` applies to
      // its nine scrapers, and the reason this zone stores an outlet at all.
      //
      // Only when nothing was ASKED for, though. Dominance is a problem for a
      // browse; on a topic search the caller wants the matches, and capping
      // them per outlet would hide four of five pieces about one record because
      // they ran in the same place.
      const share = topic || who ? 1000 : 3;

      const rows = await q(
        env,
        `WITH f AS (
           SELECT outlet, outlet_slug, byline, title, url, published, summary, chars, tags
           FROM t0_criticism
           WHERE (? IS NULL OR published >= ?)
             AND (? IS NULL OR lower(outlet_slug) = ? OR lower(outlet) = ?)
             AND (? IS NULL OR lower(title) LIKE ?
                            OR lower(COALESCE(summary,'')) LIKE ?
                            OR lower(COALESCE(tags,'')) LIKE ?
                            OR lower(COALESCE(byline,'')) LIKE ?)
         ), ranked AS (
           SELECT *, row_number() OVER (PARTITION BY outlet_slug ORDER BY ${by.sql}) AS rn
           FROM f
         )
         SELECT outlet, byline, title, published, url, tags,
                -- Clipped again here, and deliberately. The stored blurb runs to
                -- 700 chars, which at twenty rows is the whole byte budget and
                -- returns eleven links instead of twenty. A dek is enough to
                -- decide whether to follow one, and the count says there is more
                -- behind it.
                substr(COALESCE(summary,''), 1, 320) AS summary,
                CASE WHEN chars > 320 THEN chars END AS blurb_chars
         FROM ranked WHERE rn <= ?
         ORDER BY ${by.sql}
         LIMIT ?`,
        since ?? null, since ?? null,
        who, who, who,
        like, like, like, like, like,
        share, probe(ctx)
      );

      // An empty answer is explained, and the two reasons are not the same
      // answer. "Nothing matched" is a fact about the question; "the press has
      // not been read yet" is a fact about the pipeline, and a caller told the
      // first when the second is true will report that nobody has written about
      // an artist all year.
      if (!rows.length) {
        const [{ n }] = await q(env, `SELECT count(*) AS n FROM t0_criticism`);
        return {
          rows: [],
          returned_count: 0,
          has_more: false,
          note: n
            ? `nothing in ${n} collected pieces matched`
            : "no press has been collected yet — this is an empty zone, not an empty week",
          order: by.order,
        };
      }
      return ordered(cap(rows, ctx), by);
    },
  },

  taste_profile: {
    class: "authored", domain: "world", kind: "judgement",
    reads: ["t1_taste"],
    description:
      "What the owner SAYS they like — stated preferences: venues and orgs they rate, things they seek out, things they avoid. Distinct from `taste`, which is revealed behaviour (play counts). When the two disagree, that gap is usually the interesting part.",
    schema: { type: "object", properties: {} },
    async run(env, _args, ctx) {
      const rows = await q(env, `SELECT kind, key, value FROM t1_taste ORDER BY kind, key, id LIMIT ?`, probe(ctx));
      return cap(rows, ctx);
    },
  },

  // The one tool that justifies one record rather than seven APIs: every other
  // tool reads a single table, but ADR-0001 exists so `taste ⋈ notes ⋈
  // scrobbles` can be asked as one question.
  around_the_time: {
    class: "lens", domain: "*", kind: "mixed",
    reads: ["t0_book", "t0_film", "t0_music", "t0_tv", "t1_notes"],
    description:
      "For any question framed by TIME rather than by topic: 'what was I up to last week', 'the week of Nov 8–14', 'in March', 'lately', 'has my listening or watching dropped since September' (one call per window, then compare). One call spans writing, listening, reading and watching, so reach for it before `consumption`, several single-medium calls, or a local `git log` (`project_activity` adds the commits). What was going on around a period: what the owner wrote, listened to, read or watched. Answers 'what were they thinking about in March' — a window, not a topic. Periods are forgotten more easily than subjects, so this is often the useful lens.",
    schema: {
      type: "object",
      properties: {
        from: { type: "string", description: "ISO date, e.g. 2026-03-01" },
        to: { type: "string", description: "ISO date, e.g. 2026-03-31" },
      },
      required: ["from", "to"],
    },
    async run(env, { from, to }, ctx) {
      const notes = await q(
        env,
        `SELECT 'note' AS kind, title AS label, substr(created,1,10) AS when_
         FROM t1_notes WHERE substr(created,1,10) BETWEEN ? AND ?
         ORDER BY created LIMIT 8`,
        from, to
      );
      // Ties broken by name, so the five are the same five on every call.
      const music = await q(
        env,
        `SELECT 'artist' AS kind, artist AS label, plays
         FROM (${MUSIC_WINDOW_ARTISTS})
         ORDER BY plays DESC, artist LIMIT 5`,
        from, to
      );
      // Ratings ride along: "X was watched" and "X was watched and rated 5"
      // are different facts, and the second is the one worth having. Each
      // branch is limited separately — a single LIMIT over the UNION let a
      // heavy film month discard the books entirely.
      const films = await q(
        env,
        `SELECT 'film' AS kind, title AS label, substr(created,1,10) AS when_,
                nullif(CAST(rating AS TEXT),'') AS rating, '0-5' AS scale
         FROM t0_film WHERE substr(created,1,10) BETWEEN ? AND ?
         ORDER BY created LIMIT 4`,
        from, to
      );
      const books = await q(
        env,
        `SELECT 'book' AS kind, title AS label, substr(created,1,10) AS when_,
                nullif(CAST(my_rating AS TEXT),'0') AS rating, '0-5' AS scale
         FROM t0_book WHERE substr(created,1,10) BETWEEN ? AND ?
           AND shelf = 'read'
         ORDER BY created LIMIT 4`,
        from, to
      );
      // The scale string is doing real work on this branch. A show is IN the
      // window because its last episode was, and the number beside it is every
      // episode ever watched of it — so `5` on a June row means "five in total,
      // the last of them in June", not "five during June". Labelled 'episodes'
      // it read as the second, and there is no column here that could mean it:
      // t0_tv is one row per show and holds no per-episode dates at all.
      const tv = await q(
        env,
        `SELECT 'tv' AS kind, title AS label, substr(created,1,10) AS when_,
                CAST(episodes_watched AS TEXT) AS rating,
                'episodes watched in total, not in this window' AS scale
         FROM t0_tv WHERE substr(created,1,10) BETWEEN ? AND ?
         ORDER BY created LIMIT 4`,
        from, to
      );
      // Interleaved, not concatenated. The per-branch LIMITs above exist so a
      // heavy film month cannot discard the books — but 8+5+4+4+4 is 25 against
      // a 20-row cap, so concatenating handed the cap the same starvation from
      // the other end: in a full month (March 2026 fills every branch) books
      // lost one row and television lost all four, every time. Round-robin
      // means the cap trims the tail of each source rather than the last source
      // whole.
      const branches = [notes, music, films, books, tv];
      const all = [];
      for (let i = 0; branches.some((b) => i < b.length); i++) {
        for (const b of branches) if (i < b.length) all.push(b[i]);
      }
      if (!all.length) {
        return { rows: [], returned_count: 0, has_more: false,
                 note: `nothing recorded between ${from} and ${to} — check the last_logged dates from consumption, the exports lag` };
      }
      // What the window actually held, beside what fit in it (ADR-0023 §1).
      // The per-branch limits above are small by necessity, and music is the
      // worst of them: five artists off a month that can hold three hundred.
      // A reader handed five rows and no denominator concluded the month WAS
      // five artists, which is the one thing this tool must not let them do.
      // One statement, six subqueries, and the window bound six times over —
      // rather than `?1`/`?2` bound once, which SQLite understands and every
      // other statement in this file does not use. Consistency is worth two
      // lines here: the binds are generated, so they cannot fall out of step
      // with the placeholders by hand.
      //
      // Music off the per-day rollup, not the stream: the two t0_music scans
      // here were 88k of the 91k rows this statement read (see MUSIC_TOTAL).
      const IN_WINDOW = "substr(created,1,10) BETWEEN ? AND ?";
      const [held] = await q(
        env,
        `SELECT (SELECT count(artist) FROM (${MUSIC_WINDOW_ARTISTS})) AS artists,
                (SELECT COALESCE(sum(plays), 0) FROM t0_music_day WHERE day BETWEEN ? AND ?) AS plays,
                (SELECT count(*) FROM t1_notes WHERE ${IN_WINDOW}) AS notes,
                (SELECT count(*) FROM t0_film  WHERE ${IN_WINDOW}) AS films,
                (SELECT count(*) FROM t0_book  WHERE ${IN_WINDOW} AND shelf = 'read') AS books,
                (SELECT count(*) FROM t0_tv    WHERE ${IN_WINDOW}) AS tv`,
        ...Array.from({ length: 6 }, () => [from, to]).flat()
      );
      const counted = [
        held?.notes ? `${held.notes} notes` : null,
        held?.artists ? `${held.artists} artists over ${held.plays} plays` : null,
        held?.films ? `${held.films} films` : null,
        held?.books ? `${held.books} books` : null,
        held?.tv ? `${held.tv} shows last watched` : null,
      ].filter(Boolean).join(" · ");
      const capped = cap(all, ctx);
      return {
        ...capped,
        scope: `${from} → ${to} held ${counted || "nothing"}; these rows are the head of each, not the whole`,
        ...(capped.note ? {} : { note: "each medium is limited separately so a heavy month cannot starve the others — read the rows as a sample of the window and `scope` as its size" }),
      };
    },
  },

  ratings: {
    class: "revealed", domain: "*", kind: "judgement",
    reads: ["t0_anime", "t0_beer", "t0_book", "t0_film", "t1_visits"],
    // Restaurant visits are the owner's own record and never public; films,
    // books and beer are profiles on services that may be. One medium per call,
    // so one grade per call.
    readsFor: ({ medium }) => ({
      films: ["t0_film"], books: ["t0_book"],
      beer: ["t0_beer"], restaurants: ["t1_visits"], anime: ["t0_anime"],
    })[medium] ?? ["t0_anime", "t0_beer", "t0_book", "t0_film", "t1_visits"],
    description:
      "For 'what did I think of…', 'my favourite films or books or beers', 'what did I dislike' (order='lowest'), and anything that has to skip what they already know. For 'which films by director X have I seen' pass `director`. For 'have I seen / read / had X?' pass `title`: it searches every logged item in that medium (or all of them), rated or not, and says plainly when nothing matches. A film with status 'dropped' was started and not finished; pass dropped:true for the whole list of those. Check each candidate this way before recommending it, because a top-twenty answer that lacks X does NOT mean they haven't seen X. What the owner rated and how highly, per medium. Use this to judge taste from behaviour rather than prose \u2014 `verdicts` has only 10 written opinions, while they have rated 720 films, 409 books, 1,906 beers and 93 restaurants, plus every anime on their MyAnimeList. Scales differ per medium and are returned with each row; do not compare a 9.5 restaurant to a 5 film, or either to a 9 anime on MAL's 1-10 scale. Default order is their rating, highest first, so a truncated answer is the TOP twenty and not a sample \u2014 pass order='recent' for what they have rated lately, which is a different twenty entirely.",
    schema: {
      type: "object",
      properties: {
        medium: { type: "string", description: "films | books | beer | restaurants | anime" },
        min_rating: { type: "number", description: "Only at or above this, on that medium's own scale." },
        order: { type: "string", description: "rated (default, highest first) | lowest (lowest-rated first: what they disliked) | recent" },
        title: { type: "string", description: "Look up one title (substring, case-insensitive) instead of ranking. Returns every logged match, rated or not; books carry their shelf, so 'to-read' means not read yet." },
        director: { type: "string", description: "Films only: every logged film by a director (substring, case-insensitive), rated or not. 'Which Ken Russell films have I seen?'" },
        dropped: { type: "boolean", description: "Films only: list every film they started and did not finish (their didn't-finish list), instead of ranking. These carry no rating and no date." },
      },
    },
    async run(env, { medium, min_rating, order, title, director, dropped }, ctx) {
      if (dropped === true) return droppedFilms(env, ctx);
      if (typeof director === "string" && director.trim()) {
        return ratingsLookup(env, { medium, director: director.trim() }, ctx);
      }
      if (typeof title === "string" && title.trim()) {
        return ratingsLookup(env, { medium, title: title.trim() }, ctx);
      }
      // scale is carried per row because the mediums disagree: Letterboxd and
      // Goodreads are 0-5, the restaurant log is 0-10. Returning a bare 9.5
      // invites an assistant to read it as "off the charts" on a five-point
      // scale, or a 4.5 film as mediocre.
      const SRC = RATINGS_SRC;
      const picked = medium ? { [medium]: SRC[medium] } : SRC;
      const out = [];
      // One axis for the whole answer, but its SQL is per medium: each keeps its
      // rating in a different column. The two facts swap places rather than one
      // replacing the other, so whichever leads, ties break on the other one
      // before they fall through to `id`.
      let axis = "rated", complaint = null;
      for (const [name, d] of Object.entries(picked)) {
        if (!d) continue;
        const floor = min_rating ?? 0;
        const by = ordering(order, {
          rated:  `CAST(${d.col} AS REAL) DESC, created DESC`,
          // Unrated rows are already excluded above (0 means unrated, never
          // "rated zero"), so this is the bottom of what they actually rated:
          // 'what did I dislike', which the top-first default can never reach.
          lowest: `CAST(${d.col} AS REAL) ASC, created DESC`,
          recent: `created DESC, CAST(${d.col} AS REAL) DESC`,
        });
        axis = by.order;
        complaint = by.note ?? null;
        // origin_ref on t0_film is the Letterboxd permalink — it was published
        // all along and no tool returned it, so an assistant could name a film
        // but never point at it.
        const urlCol = d.url ? `${d.url} AS url,` : "";
        const rows = await q(
          env,
          `SELECT ${d.label} AS label, CAST(${d.col} AS REAL) AS rating, ${urlCol}
                  substr(created,1,10) AS when_${selectMeta(d.extra)}
           FROM ${d.table}
           WHERE ${d.col} IS NOT NULL AND CAST(${d.col} AS REAL) > 0
             AND CAST(${d.col} AS REAL) >= ? ${d.where ?? ""}
           ORDER BY ${by.sql}, id
           LIMIT ?`,
          floor, medium ? probe(ctx) : probe(ctx, 5)
        );
        for (const r of rows) out.push({ medium: name, scale: d.scale, ...withMeta(r, d.extra) });
      }
      const capped = cap(out, ctx);
      // Only when a beer row actually survived the cap. An unfiltered call
      // returns five of each medium, and a calibration note about a medium the
      // caller cannot see in the answer is noise they have to rule out.
      const notes = [complaint];
      if (capped.rows.some((r) => r.medium === "beer")) {
        notes.push(BEER_CALIBRATION_POINTER, BEER_META_GAP);
      }
      const note = notes.filter(Boolean).join(" \u00b7 ");
      return ordered(capped, { order: axis, ...(note ? { note } : {}) });
    },
  },

  facets: {
    class: "revealed", domain: "*", kind: "judgement",
    reads: ["t0_beer"],
    description:
      "For drinking questions: 'which beer styles do I rate highest', 'which breweries do I keep going back to', 'where in DC have I checked in most' or 'where can I get beer near X'. by:'venue' is the only record of the bars, taprooms and bottle shops they actually drink at, because `places` holds restaurants only. How the owner rates a medium BROKEN DOWN by a facet of the thing itself \u2014 for beer: by style family, by full style, by brewery, by venue, or by the beer. One row per group with how many check-ins, how many carried a rating, the mean, the best and the last. `ratings` returns twenty rows out of 1,906 and so cannot answer 'which styles do they rate highest'; this can, because a rollup is a summary rather than a page of a set. Ordered by how often they reached for it, which is the honest default \u2014 a mean over two check-ins is not a preference. Pass min_n:2 with by:'beer' for the beers they went back to, which is the rarest thing in this record.",
    schema: {
      type: "object",
      properties: {
        medium: { type: "string", description: "beer" },
        by: { type: "string", description: "family | style | brewery | venue | beer" },
        min_n: { type: "number", description: "Only groups with at least this many check-ins. Default 1." },
        order: { type: "string", description: "played (default, most check-ins first) | rated | recent" },
      },
    },
    async run(env, { medium, by, min_n, order }, ctx) {
      // Beer alone, because beer alone has facets in the store. Film carries a
      // year and books an author, and either could be added here the day
      // somebody checks what the column actually holds \u2014 the registry is the
      // extension point, and a medium listed before that check is a claim
      // nobody verified.
      const M = {
        beer: {
          table: "t0_beer",
          unit: "check-ins",
          scale: "0-5",
          // Every one of these is NULL or "" on a check-in that came from the
          // RSS feed rather than the CSV export. Grouping would give them a
          // bucket of their own named "", so they are excluded and counted
          // separately \u2014 an unknown style is a gap in the export, not a style.
          by: {
            // Untappd styles are "Family - Substyle" ("IPA - Hazy", "Stout -
            // Irish Dry"). The family is what a reader means by "what do they
            // drink"; the full string is what they mean by "which exact
            // corner". Both, because twenty rows of substyle is a sample of the
            // vocabulary and twenty rows of family is most of it.
            family: { show: `trim(CASE WHEN instr(beer_type, ' - ') > 0
                                       THEN substr(beer_type, 1, instr(beer_type, ' - ') - 1)
                                       ELSE beer_type END)` },
            style: { show: "beer_type" },
            brewery: { show: "brewery_name" },
            venue: { show: "venue_name" },
            // The one facet with a published counterpart: `medium` counts
            // distinct beers and repeats on lower(beer_name), so grouping this
            // on the raw string would let `min_n:2` return a different set from
            // the `repeat_count` sitting beside it. Group on the same key and
            // show a real name off it.
            beer: { show: "min(beer_name)", group: "lower(beer_name)" },
          },
          score: "nullif(CAST(nullif(rating_score,'') AS REAL), 0)",
        },
      };
      const d = M[medium];
      if (!d) {
        return {
          rows: [],
          note: medium
            ? `no facets for '${medium}' \u2014 this tool covers: ${Object.keys(M).join(", ")}`
            : `name a medium \u2014 this tool covers: ${Object.keys(M).join(", ")}`,
        };
      }
      const names = Object.keys(d.by);
      const key = names.includes(by) ? by : names[0];
      const { show, group = d.by[key].show } = d.by[key];

      const floor = Number.isFinite(min_n) && min_n > 1 ? Math.floor(min_n) : 1;
      // `played` first, and deliberately. A mean is the number a reader wants
      // and the number that misleads: one check-in of one saison at 4.5 outranks
      // forty hazy IPAs averaging 4.0 on any rating axis, and reads as a
      // favourite. Sorting by how often they actually reached for it puts the
      // groups that carry weight at the top, and `rated` is one argument away.
      const by_ = ordering(order, {
        played: "n DESC, mean DESC",
        rated:  "mean DESC, n DESC",
        recent: "last DESC, n DESC",
      });

      const rows = await q(
        env,
        // GROUP BY the alias, so the family expression is written once. `n`
        // counts check-ins and `rated` counts the ones that carried a score:
        // 58 of 1,964 beer rows have no rating, and a mean whose base is not
        // stated is a mean a reader will attach to the wrong number.
        `SELECT ${show} AS facet,
                ${group} AS grp,
                count(*) AS n,
                count(${d.score}) AS rated,
                round(avg(${d.score}), 2) AS mean,
                max(${d.score}) AS best,
                max(substr(created,1,10)) AS last
         FROM ${d.table}
         WHERE ${group} IS NOT NULL AND trim(${group}) <> ''
         GROUP BY grp
         HAVING count(*) >= ?
         ORDER BY ${by_.sql}, grp
         LIMIT ?`,
        floor, probe(ctx)
      );

      // How much of the medium this breakdown actually covers. Without it a
      // reader takes the top row as the top of everything, when the facet may
      // be blank on a fifth of the record.
      const [cov] = await q(
        env,
        `SELECT count(*) AS total,
                sum(CASE WHEN ${group} IS NULL OR trim(${group}) = '' THEN 1 ELSE 0 END) AS blank
         FROM ${d.table}`
      );

      const notes = [];
      if (!names.includes(by) && by) {
        notes.push(`no facet called '${by}' \u2014 grouped by ${key}; this medium offers ${names.join(", ")}`);
      }
      if (cov?.blank) {
        notes.push(`${cov.blank} of ${cov.total} ${d.unit} carry no ${key} and are not in any group below \u2014 that field is in the CSV export only`);
      }
      if (by_.order === "rated") {
        notes.push("sorted by mean, so a group of one sits beside a group of forty \u2014 read `n` before reading the order");
      }
      if (floor > 1) {
        notes.push(`only groups with at least ${floor} ${d.unit}`);
      }
      notes.push(BEER_CALIBRATION_POINTER);

      // The group key is named for what it IS \u2014 `brewery`, `family` \u2014 rather
      // than sitting under a generic `facet`, so a row read on its own still
      // says what it is a row about.
      const shaped = rows.map(({ facet, grp, ...rest }) => ({ medium, [key]: facet, ...rest }));
      return ordered(
        { ...cap(shaped, ctx), scale: d.scale },
        { order: by_.order, note: notes.join(" \u00b7 ") }
      );
    },
  },

  reviews: {
    class: "authored", domain: "culture", kind: "text",
    reads: ["t1_film_review"],
    description:
      "The owner's written film reviews from Letterboxd \u2014 115 of them, in their own words, each with a link. Far more of their actual criticism than `verdicts` (10). Search by topic or filter to a minimum rating; quote them rather than paraphrasing. Newest watch first by default; pass order='rated' for the films they thought most of.",
    schema: {
      type: "object",
      properties: {
        topic: { type: "string", description: "Match against film title or review text." },
        min_rating: { type: "number", description: "Only films rated at least this, 0-5." },
        order: { type: "string", description: "recent (default, newest watch first) | rated" },
      },
    },
    async run(env, { topic, min_rating, order }, ctx) {
      const like = topic ? likeOf(topic) : null;
      // Same cast the min_rating filter already used: the column is TEXT off a
      // Letterboxd export, so an uncast DESC would rank '5' above '4.5' by luck
      // and '10' below both if the scale ever moved.
      const stars = "CAST(nullif(rating,'') AS REAL)";
      const by = ordering(order, {
        recent: `created DESC, ${stars} DESC`,
        rated:  `${stars} DESC, created DESC`,
      });
      const rows = await q(
        env,
        `SELECT title, year, rating, review, url, substr(created,1,10) AS watched
         FROM t1_film_review
         WHERE (? IS NULL OR lower(title) LIKE ? OR lower(review) LIKE ?)
           AND (? IS NULL OR CAST(nullif(rating,'') AS REAL) >= ?)
         ORDER BY ${by.sql}, id
         LIMIT ?`,
        like, like, like,
        min_rating ?? null, min_rating ?? 0,
        probe(ctx)
      );
      return ordered(cap(rows, ctx), by);
    },
  },

  collection: {
    class: "possession", domain: "culture", kind: "entity",
    reads: ["t0_music", "t1_collection"],
    description:
      "For 'what do I own' and decisions about it: 'help me pick a fragrance from what I have', 'which records should I sell or never play' (order='played'), 'what board games do we have'. What the owner OWNS, which is not what they consumed: 89 vinyl records, 66 DVDs, 24 board games, 7 fragrances. Buying and keeping a thing is a stronger signal than playing it once \u2014 use this when the question is about taste they committed to. Fragrances carry the owner's own written notes; board games carry their 1-5 rating and, often, a note on why — owning a game is not the same as liking it. Most recently acquired first; order='oldest' reaches what has been on the shelf longest, and order='played' ranks vinyl by scrobbles \u2014 owning a record and wearing it out are different claims. Every answer carries the `genres` vocabulary, which is a few coarse buckets the owner typed into their own inventory rather than a taxonomy: read a genre this shelf has no bucket for as unrecorded, never as absent.",
    schema: {
      type: "object",
      properties: {
        kind: { type: "string", description: "vinyl | dvd | board_game | fragrance" },
        topic: { type: "string", description: "Match against title, creator or genre. Genre is a closed handful of hand-kept buckets, returned as `genres` on every answer — a word outside them cannot match, so a miss is a gap in the vocabulary and not in the shelf." },
        order: { type: "string", description: "recent (default, newest acquisition) | oldest | played (vinyl scrobbles)" },
      },
    },
    async run(env, { kind, topic, order }, ctx) {
      const like = topic ? likeOf(topic) : null;
      // Undated rows go last on BOTH date axes. `acquired` is empty for a good
      // part of the shelf, and an ASC sort that took '' at face value would open
      // "what has been sitting longest" with everything nobody dated.
      const by = ordering(order, {
        recent: "COALESCE(c.acquired,'') DESC, c.title",
        oldest: "nullif(c.acquired,'') IS NULL, nullif(c.acquired,'') ASC, c.title",
        played: "p.plays IS NULL, p.plays DESC, c.title",
      });
      const rows = await q(
        env,
        // plays is computed, not stored. The sheet records what is owned and the
        // store holds 40,561 scrobbles, so the count is a join rather than a
        // field to keep in sync, and fresher than the enrichment it replaces.
        // Matched on artist AND album (74 of 89): artist alone reported the
        // total Bladee plays against every Bladee record.
        `SELECT c.kind, c.title, c.creator, c.genre, c.form, c.acquired,
                c.url, c.thoughts, c.rating, c.rating_note, c.cost, c.retailer, p.plays
         FROM t1_collection c
         LEFT JOIN (
           SELECT lower(artist) AS a, lower(album) AS al, count(*) AS plays
           FROM t0_music GROUP BY 1, 2
         ) p ON c.kind = 'vinyl'
            AND lower(c.creator) = p.a AND lower(c.title) = p.al
         WHERE (? IS NULL OR c.kind = ?)
           AND (? IS NULL OR lower(c.title) LIKE ? OR lower(COALESCE(c.creator,'')) LIKE ?
                          OR lower(COALESCE(c.genre,'')) LIKE ?)
         ORDER BY ${by.sql}, c.id
         LIMIT ?`,
        kind ?? null, kind ?? null,
        like, like, like, like,
        probe(ctx)
      );
      // Drop the columns a given kind does not use rather than emitting a wall
      // of nulls — a board game has no genre and a DVD has no thoughts.
      const out = rows.map((r) => Object.fromEntries(
        Object.entries(r).filter(([, v]) => v !== null && v !== "")
      ));

      // A topic that matched nothing is the dangerous answer here, because
      // `topic` is matched against `genre` and `genre` is a hand-kept sheet
      // column with a closed handful of values in it — not a taxonomy anyone
      // agreed to. An empty answer to topic:'ambient' means the sheet has no
      // bucket by that name; it does not mean the shelf holds none, and a
      // reader with no way to tell the two apart will say the wrong one
      // (ADR-0023 §3). So a miss returns the vocabulary rather than nothing.
      if (!out.length && topic) {
        const vocab = await q(
          env,
          `SELECT genre AS name, count(*) AS n FROM t1_collection
           WHERE genre IS NOT NULL AND genre != ''
             AND (? IS NULL OR kind = ?)
           GROUP BY 1 ORDER BY n DESC LIMIT 20`,
          kind ?? null, kind ?? null
        );
        return {
          rows: [], returned_count: 0, has_more: false,
          ...(vocab.length ? { genres: vocab.map((r) => `${r.name} (${r.n})`) } : {}),
          note: vocab.length
            ? `nothing matched '${topic}'. Genre here is a free-text column on the owner's own inventory, and the genres listed above are the whole of it — a word that is not one of those buckets cannot match, whatever is actually on the shelf. Ask by title or creator instead, or use taste for what they play.`
            : `nothing matched '${topic}', and nothing on this shelf carries a genre at all — so a miss says nothing either way. Ask by title or creator instead, or use taste for what they play.`,
        };
      }

      // The vocabulary rides along on every genre-bearing answer too, so a
      // caller learns the buckets exist before it reasons about a gap in them
      // rather than after.
      const shelf = await q(
        env,
        `SELECT genre AS name, count(*) AS n FROM t1_collection
         WHERE genre IS NOT NULL AND genre != '' AND (? IS NULL OR kind = ?)
         GROUP BY 1 ORDER BY n DESC LIMIT 20`,
        kind ?? null, kind ?? null
      );
      const capped = cap(out, ctx);
      const note = [
        capped.note,
        shelf.length
          ? `genre is ${shelf.length} hand-assigned buckets on the owner's own inventory — coarse by construction, and never a claim that nothing outside them is on the shelf`
          : null,
      ].filter(Boolean).join(" · ");
      return ordered({
        ...capped,
        ...(shelf.length ? { genres: shelf.map((r) => `${r.name} (${r.n})`) } : {}),
        ...(note ? { note } : {}),
      }, by);
    },
  },

  watching: {
    class: "revealed", domain: "culture", kind: "entity",
    reads: ["t0_tv", "t0_anime"],
    description:
      "What the owner started and has not finished, per show: episodes watched, how long since the last one, and an episode total where one is known. Trakt is the record of what is actually watched and is what every status here is derived from. MyAnimeList supplies denominators only — the list was abandoned in August 2023, so the word they last filed against a title is returned as `declared` and clearly dated, never as the current state. Filter status='stalled' for what quietly stopped, or declared='dropped' for what they abandoned on purpose back when they were still keeping the list. For 'have I seen / am I partway through <show>' pass `title`: every show they have watched is here, and a list without it truncates.",
    schema: {
      type: "object",
      properties: {
        status: {
          type: "string",
          description:
            "watching | stalled | completed | unknown. All four are DERIVED from Trakt activity and none is something the owner said. `completed` and `stalled` need an episode total, so a show without one is `unknown` however plainly it ended.",
        },
        declared: {
          type: "string",
          description:
            "watching | completed | dropped | on_hold | plan_to_watch — the owner's own MyAnimeList word, frozen 2023-08-31. A historical fact about the list, not a claim about now.",
        },
        stalled_since: {
          type: "string",
          description:
            "ISO date. Only shows whose last episode was on or before it, and which are not already finished.",
        },
        order: { type: "string", description: "oldest (default, longest untouched first) | recent | rated" },
        title: { type: "string", description: "One show by title (substring, case-insensitive). The way to ask whether they have seen it at all." },
      },
    },
    async run(env, { status, declared, stalled_since, order, title }, ctx) {
      const titleLike = typeof title === "string" && title.trim()
        ? clipLike(`%${title.trim().toLowerCase().replace(/[\\%_]/g, (c) => "\\" + c)}%`) : null;
      // Today, bound rather than read inside SQL, so the same call against the
      // same bundle is reproducible from outside and the day boundary is the
      // worker's rather than D1's.
      const today = new Date().toISOString().slice(0, 10);
      // What counts as stalled, in one place. 180 days is a season and a half:
      // long enough that a gap is not a break between cours, short enough that
      // a show abandoned last winter shows up before it is a year gone.
      const STALL_DAYS = 180;

      // Two vocabularies now, because there are two sources and they no longer
      // mean the same kind of thing. Everything in STATUSES is worked out here
      // from Trakt; everything in DECLARED is a word the owner typed into a
      // list they stopped keeping. Collapsing them is what made a 2023 edit
      // read as "currently watching" for three years.
      const STATUSES = ["watching", "stalled", "completed", "unknown"];
      const DECLARED = ["watching", "completed", "dropped", "on_hold", "plan_to_watch"];
      const norm = (v) =>
        typeof v === "string" ? v.trim().toLowerCase().replace(/[\s-]+/g, "_") : "";

      const askedStatus = norm(status);
      const askedDeclared = norm(declared);
      // `dropped`, `on_hold` and `plan_to_watch` used to be status values and
      // the old schema advertised them, so a caller still asking that way is
      // answered rather than silently given everything. They are declarations,
      // so the ask is routed to the column that still holds them.
      const rerouted = STATUSES.includes(askedStatus) ? null
        : DECLARED.includes(askedStatus) ? askedStatus : null;
      const wantStatus = STATUSES.includes(askedStatus) ? askedStatus : null;
      const wantDeclared = DECLARED.includes(askedDeclared) ? askedDeclared
        : rerouted;

      const by = ordering(order, {
        oldest: "(last_watched IS NULL), last_watched ASC",
        recent: "(last_watched IS NULL), last_watched DESC",
        rated:  "score DESC, last_watched DESC",
      });

      // The spine is Trakt, because that is where watching leaves a trace
      // (ADR-0025). MAL is joined in twice and for two different reasons:
      //
      //   `shelf`, on show_key, sums episode totals across every season entry —
      //   Trakt counts a show and MAL files a season each, so the denominator
      //   only measures the same thing as the numerator once it is summed.
      //
      //   the scalar subqueries, on match_key, read the exact entry for that
      //   title. `declared` and `score` are annotations on one list row and
      //   must not be smeared across a rollup.
      const rows = await q(
        env,
        `WITH shelf AS (
           SELECT show_key AS k,
                  sum(CAST(episodes_total AS INTEGER)) AS listed_total,
                  count(*) AS seasons_listed
             FROM t0_anime
            WHERE show_key <> ''
            GROUP BY show_key
         ),
         seen AS (
           SELECT t.id AS id, t.title AS title, t.url AS url,
                  t.imdb AS imdb, t.year AS year,
                  CAST(t.episodes_watched AS INTEGER) AS watched,
                  CAST(t.seasons_touched AS INTEGER) AS seasons_touched,
                  nullif(substr(t.created, 1, 10), '') AS last_watched,
                  shelf.listed_total AS listed_total,
                  shelf.seasons_listed AS seasons_listed,
                  (SELECT a.status FROM t0_anime a
                    WHERE a.match_key = t.match_key AND t.match_key <> ''
                    LIMIT 1) AS declared,
                  (SELECT CAST(a.score AS INTEGER) FROM t0_anime a
                    WHERE a.match_key = t.match_key AND t.match_key <> ''
                    LIMIT 1) AS score,
                  (SELECT a.url FROM t0_anime a
                    WHERE a.match_key = t.match_key AND t.match_key <> ''
                    LIMIT 1) AS mal_url
             FROM t0_tv t
             LEFT JOIN shelf ON shelf.k = t.show_key AND t.show_key <> ''
         ),
         graded AS (
           SELECT seen.*,
                  -- A denominator is believed only if it can still be true. MAL
                  -- closed while Trakt kept counting, so a show whose later
                  -- seasons were never listed rolls up SHORT of what has
                  -- already been watched. That is not 110% of a series; it is a
                  -- total that stopped being the total, and a ratio built on it
                  -- would read as finished-and-then-some.
                  CASE WHEN listed_total > 0 AND watched <= listed_total
                       THEN listed_total END AS total,
                  CASE WHEN listed_total IS NULL THEN 'never on the anime list'
                       WHEN listed_total > 0 AND watched > listed_total
                       THEN 'the list stops short of what Trakt has counted'
                       WHEN listed_total = 0
                       THEN 'the list carries no episode total for it'
                  END AS no_total_because
             FROM seen
         ),
         judged AS (
           SELECT graded.*,
                  CASE WHEN last_watched IS NULL THEN NULL
                       ELSE CAST(julianday(?) - julianday(last_watched) AS INTEGER)
                  END AS idle_days,
                  CASE
                    WHEN last_watched IS NULL THEN 'unknown'
                    WHEN total > 0 AND watched >= total THEN 'completed'
                    WHEN total > 0 AND watched < total
                         AND julianday(?) - julianday(last_watched) >= ? THEN 'stalled'
                    WHEN julianday(?) - julianday(last_watched) < ? THEN 'watching'
                    ELSE 'unknown'
                  END AS status
             FROM graded
         )
         SELECT * FROM judged
          WHERE (? IS NULL OR status = ?)
            AND (? IS NULL OR declared = ?)
            AND (? IS NULL OR (last_watched IS NOT NULL AND last_watched <= ?
                               AND status <> 'completed'))
            AND (? IS NULL OR lower(title) LIKE ? ESCAPE '\\')
          ORDER BY ${by.sql}, id
          LIMIT ?`,
        today,
        today, STALL_DAYS,
        today, STALL_DAYS,
        wantStatus, wantStatus,
        wantDeclared, wantDeclared,
        stalled_since ?? null, stalled_since ?? null,
        titleLike, titleLike,
        probe(ctx)
      );

      // The population, and the part of it this tool cannot measure (ADR-0023).
      // Both numbers are about the DENOMINATOR, which is the only thing MAL is
      // still trusted for: how many shows Trakt knows, and how many of those
      // the list can put a total against.
      const [held] = await q(
        env,
        `SELECT (SELECT count(*) FROM t0_tv) AS shows,
                (SELECT count(*) FROM t0_tv t
                  WHERE t.show_key <> '' AND EXISTS (
                    SELECT 1 FROM t0_anime a
                     WHERE a.show_key = t.show_key
                       AND CAST(a.episodes_total AS INTEGER) > 0)) AS denominated`
      );

      const out = rows.map((r) => ({
        title: r.title,
        status: r.status,
        // The owner's own word, kept beside the derived one and DATED. Without
        // the date this is the bug it replaced: a 2023 list edit reading as a
        // present-tense claim.
        ...(r.declared ? { declared: r.declared, declared_on: "2023-08-31" } : {}),
        episodes_watched: r.watched,
        episodes_total: r.total ?? null,
        ...(r.total == null && r.no_total_because
          ? { no_episode_total: r.no_total_because } : {}),
        ...(r.score > 0 ? { score: r.score, scale: "1-10" } : {}),
        last_watched: r.last_watched ?? null,
        ...(r.last_watched ? { days_since: r.idle_days } : {}),
        ...(r.seasons_touched > 0 ? { seasons_touched: r.seasons_touched } : {}),
        ...(r.url ? { url: r.url } : {}),
        ...(r.mal_url ? { mal_url: r.mal_url } : {}),
      }));

      const notes = [
        titleLike && !rows.length
          ? `no show matching '${title.trim()}' in the watch record — not watched as far as Trakt knows; anime they only listed is in ratings(medium:'anime', title:)`
          : null,
        COUNT_GAP,
        `every status here is derived from Trakt activity; \`declared\` is the owner's MyAnimeList word and the list was abandoned on 2023-08-31`,
        `stalled means no episode in ${STALL_DAYS} days with episodes still to watch — derived here, never declared`,
        held?.shows
          ? `${held.denominated} of ${held.shows} shows can be given an episode total; the rest can be called neither finished nor unfinished`
          : null,
        rerouted
          ? `'${rerouted}' is a declaration rather than a derived status, so it was read as declared='${rerouted}'`
          : null,
        status && !wantStatus && !rerouted
          ? `no status called '${status}' — unfiltered; this tool knows ${STATUSES.join(", ")}`
          : null,
        declared && !DECLARED.includes(askedDeclared)
          ? `no declaration called '${declared}' — unfiltered; the list knows ${DECLARED.join(", ")}`
          : null,
      ].filter(Boolean);

      const capped = cap(out, ctx);
      return ordered({
        ...capped,
        scope: `${held?.shows ?? 0} shows in the television record; these are the head of it`,
        note: [capped.note, ...notes].filter(Boolean).join(" · "),
      }, by);
    },
  },


  saves: {
    class: "intent", domain: "*", kind: "pointer",
    reads: ["t0_raindrop"],
    description:
      "Links the owner bookmarked \u2014 about 2,500 of them across nine years. Filter by platform (youtube, substack, x, pinterest, tiktok, soundcloud...), by collection (the owner's own buckets: Gift Ideas, thought-provoking, aesthetically-pleasing, want-to-think-about, Tattoo Inspiration, yummy...), by kind, by tag, by shape (own | utterance | artifact | pointer), or by topic, which is searched by meaning, not just by words in the title. Call with no arguments to see which platforms and collections exist before narrowing. A save is intent, not consumption: it caught their attention, they did not necessarily finish it. Only `note` is the owner's own words; `post_text` and `by` are the saved post's text and its author — never quote those as the owner.",
    schema: {
      type: "object",
      properties: {
        topic: { type: "string", description: "What the save is about, in any words. Matched by meaning against the title, the owner's note, the saved post's text and the page's excerpt, so 'how cities shape loneliness' finds a save titled something else entirely. Saves that contain the exact words come first." },
        platform: { type: "string", description: "youtube | substack | x | pinterest | tiktok | soundcloud | etsy ..." },
        collection: { type: "string", description: "One of the owner's collections, e.g. 'thought-provoking'." },
        kind: { type: "string", description: "link | article | video | image | audio | document" },
        tag: { type: "string", description: "A single tag." },
        since: { type: "string", description: "ISO date; only saves on or after." },
        with_note: { type: "boolean", description: "Only saves the owner wrote a note on (about 50 — their own words, the rarest and most telling)." },
        shape: { type: "string", description: "own (their own posts) | utterance (a tweet or note that IS the content) | artifact (an image that is the content) | pointer (a link to something elsewhere)" },
      },
    },
    async run(env, { topic, platform, collection, kind, tag, since, with_note, shape }, ctx) {
      const like = topic ? likeOf(topic) : null;

      // With nothing to narrow by, return the AXES rather than 20 arbitrary
      // links. A flat sample of a 2,188-item library teaches an assistant
      // nothing about what is in it; the facets tell it what it can ask next,
      // which is the same job the standing brief does one level up.
      if (!topic && !platform && !collection && !kind && !tag && !since && !with_note && !shape) {
        const plats = await q(env,
          `SELECT platform AS name, count(*) AS n FROM t0_raindrop
           GROUP BY 1 ORDER BY n DESC LIMIT 10`);
        const cols = await q(env,
          `SELECT collection AS name, count(*) AS n FROM t0_raindrop
           WHERE collection <> '' GROUP BY 1 ORDER BY n DESC LIMIT 10`);
        const [tot] = await q(env,
          `SELECT count(*) AS n, min(substr(created,1,10)) AS oldest,
                  max(substr(created,1,10)) AS newest FROM t0_raindrop`);
        return {
          rows: [],
          total: tot?.n ?? 0,
          span: `${tot?.oldest ?? "?"} .. ${tot?.newest ?? "?"}`,
          platforms: plats,
          collections: cols,
          note: "no filter given — these are the axes; call again with one to get links",
        };
      }

      // Every filter but the topic, shared by both ways of finding a save.
      const FILTERS = `(? IS NULL OR lower(platform) = lower(?))
           AND (? IS NULL OR lower(collection) = lower(?))
           AND (? IS NULL OR kind = ?)
           AND (? IS NULL OR lower(COALESCE(tags,'')) LIKE ?)
           AND (? IS NULL OR substr(created,1,10) >= ?)
           AND (? IS NULL OR note <> '')
           AND (? IS NULL OR shape = lower(?))`;
      const fparams = [
        platform ?? null, platform ?? "",
        collection ?? null, collection ?? "",
        kind ?? null, kind ?? "",
        tag ?? null, tag ? likeOf(tag) : "",
        since ?? null, since ?? "",
        with_note ? 1 : null,
        shape ?? null, shape ?? "",
      ];
      const COLS = `id, title, url, kind, platform, collection, tags, shape,
                nullif(note,'') AS note, nullif(by,'') AS by,
                nullif(substr(post_text,1,280),'') AS post_text, substr(created,1,10) AS saved`;

      // Words and meaning together. A save that contains the exact words is the
      // surest hit and comes first; meaning finds the ones that say it another
      // way (a title is often the page's marketing; the owner's note, the post's
      // own text and the excerpt carry what it is about). Meaning alone has no
      // floor — it always returns the nearest saves — so a topic that nothing
      // contains and nothing sits close to is said to be weak, not dressed up.
      // A topic is often a list ("games as unnecessary obstacles, AI and craft,
      // friction"). As one LIKE it matches nothing and, past 50 bytes, D1
      // refuses it outright. Each comma- or semicolon-separated phrase is
      // matched on its own instead, up to four.
      const phrases = topic
        ? [...new Set(topic.split(/[,;]/).map((t) => t.trim()).filter(Boolean))].slice(0, 4).map(likeOf)
        : [];
      const WORD_FIELDS = `(lower(title) LIKE ? OR lower(COALESCE(tags,'')) LIKE ?
                    OR lower(COALESCE(collection,'')) LIKE ? OR lower(COALESCE(note,'')) LIKE ?
                    OR lower(COALESCE(post_text,'')) LIKE ? OR lower(COALESCE(by,'')) LIKE ?
                    OR lower(COALESCE(excerpt,'')) LIKE ?)`;
      let rows;
      let how = "words";
      let weak = false;
      if (topic) {
        const [hits, worded] = await Promise.all([
          search(env, topic, { k: 60, index: "saves", prefix: SAVES_QUERY_PREFIX }),
          q(env,
            `SELECT ${COLS} FROM t0_raindrop
             WHERE (${phrases.map(() => WORD_FIELDS).join(" OR ")})
               AND ${FILTERS}
             ORDER BY created DESC, id LIMIT 30`,
            ...phrases.flatMap((p) => Array(7).fill(p)), ...fparams),
        ]);
        const score = new Map((hits ?? []).map((h) => [h.id, h.score]));
        const found = hits?.length
          ? await q(env,
              `SELECT ${COLS} FROM t0_raindrop
               WHERE id IN (${hits.map(() => "?").join(",")}) AND ${FILTERS}`,
              ...hits.map((h) => h.id), ...fparams)
          : [];
        // Three tiers. An exact match meaning also rates close is the surest
        // hit. Then meaning. Last, exact matches meaning did not rate at all:
        // "meditation" appears in a candle shop's blurb, and that should not
        // outrank an essay about meditation that never uses the word.
        const seen = new Set(worded.map((r) => r.id));
        const byScore = (a, b) => (score.get(b.id) ?? -1) - (score.get(a.id) ?? -1);
        const exact = worded.map((r) => ({ ...r, exact: true }));
        rows = [
          ...exact.filter((r) => score.has(r.id)).sort(byScore),
          ...found.filter((r) => !seen.has(r.id)).sort(byScore),
          ...exact.filter((r) => !score.has(r.id)),
        ].slice(0, probe(ctx)).map((r) => (score.has(r.id) ? { ...r, score: score.get(r.id) } : r));
        how = hits?.length ? (worded.length ? "words+meaning" : "meaning") : "words";
        const top = hits?.length ? Math.max(...found.map((r) => score.get(r.id) ?? 0), 0) : 0;
        weak = hits?.length > 0 && worded.length === 0 && top < SAVES_WEAK_BELOW;
      } else {
        rows = await q(env,
          `SELECT ${COLS} FROM t0_raindrop WHERE ${FILTERS}
           ORDER BY created DESC, id LIMIT ?`, ...fparams, probe(ctx));
      }
      rows = rows.map(({ id: _id, ...r }) => r);
      const [tot] = await q(env,
        `SELECT count(*) AS n, max(substr(created,1,10)) AS newest,
                sum(CASE WHEN note <> '' THEN 1 ELSE 0 END) AS noted FROM t0_raindrop`);
      // Say when the commentary is absent rather than letting silence read as
      // "these were saved without comment". 1,906 of these carry a note in
      // raindrop; none are here until a token-based sync pulls them, because the
      // MCP that seeded this snapshot does not return the field.
      const noted = tot?.noted ?? 0;
      return {
        ...cap(rows, ctx),
        scope: `searched ${tot?.n ?? 0} saves, newest ${tot?.newest ?? "?"}`,
        ...(topic ? { matched_by: {
          "words+meaning": "saves containing the exact words that are also close in meaning first (`exact`), then the closest by meaning, then other saves that merely contain the words",
          meaning: "meaning only — no save contains these exact words; closest first, with a score",
          words: "words only (the saves index is not published); newest first",
        }[how] } : {}),
        ...(weak ? { confidence: `weak — no save contains '${topic}' and none sits close to it; these are only the nearest, likely unrelated. Say so rather than presenting them as matches.` } : {}),
        ...(noted === 0
          ? { notes: "the owner's own notes on these saves are not synced yet — absence here is not evidence none were written" }
          : { notes: `${noted} of these carry a note the owner wrote; post_text is the saved post's own words, not theirs` }),
      };
    },
  },

  backlog: {
    class: "intent", domain: "*", kind: "pointer",
    reads: ["t0_book", "t0_raindrop"],
    // The kinds are not one table, and they are not one publicity either: the
    // shelves come off a Goodreads profile and the collections out of a private
    // Raindrop account. Graded as one tool, the gift list decided for the
    // reading list, and a 436-book shelf answered twenty at a time because a
    // folder of present ideas shared the door (ADR-0019 §2).
    readsFor: ({ kind }) =>
      kind === "read" || kind === "resume" || kind === "reading" ? ["t0_book"]
      : kind === "make" || kind === "buy" ? ["t0_raindrop"]
      : ["t0_book", "t0_raindrop"],   // no kind: the summary counts both piles
    description:
      "What the owner has queued but not done — things they decided they wanted and have not gotten to. Shelving a book or filing a link into a bucket is a deliberate act, which is what separates this from `saves` (attention) and from `collection` (already owned). For 'what am I reading right now' pass kind='reading'. Kinds: 'read' (the to-read shelf), 'reading' (books in progress now), 'resume' (books started and set down mid-way — the strongest candidates, since they already began), 'make' (things they want to build or cook), 'buy' (gift and shopping ideas). Call with no kind to see the sizes. Default order is newest-first; pass order='oldest' to dig up what has been sitting, which is usually the point of asking.",
    schema: {
      type: "object",
      properties: {
        kind: { type: "string", description: "read | reading | resume | make | buy" },
        topic: { type: "string", description: "Match against title or author." },
        since: { type: "string", description: "ISO date; only things queued on or after." },
        order: { type: "string", description: "recent (default) | oldest" },
      },
    },
    async run(env, { kind, topic, since, order }, ctx) {
      const like = topic ? likeOf(topic) : null;
      // Two piles, two date columns, one vocabulary: the shelves date from
      // Goodreads' date_added and the collections from raindrop's created, and
      // a caller should not have to know which pile it is asking.
      const dated = (col) => ordering(order, {
        recent: `substr(${col},1,10) DESC`,
        oldest: `substr(${col},1,10) ASC`,
      });

      // The kinds are not one table. Books carry their queue state in a shelf
      // column; the making and buying queues are raindrop collections created
      // by hand. Keeping them as named kinds rather than one union
      // means each can say what it actually knows.
      const SHELVES = {
        read: ["to-read"],
        // In progress now, not set down: the Reading Log keeps the two apart,
        // and folding them made 'what am I reading' unanswerable.
        reading: ["currently-reading"],
        resume: ["partly-read"],
      };
      const COLLECTIONS = {
        make: ["want-to-make"],
        buy: ["Gift Ideas", "Shopping"],
      };

      // No kind: return the sizes rather than an arbitrary 20 rows off one pile.
      // Same reasoning as `saves` — the shape of the backlog is the useful
      // answer when nothing has been narrowed.
      if (!kind) {
        const [b] = await q(env,
          `SELECT sum(CASE WHEN lower(shelf) = 'to-read' THEN 1 ELSE 0 END) AS to_read,
                  sum(CASE WHEN lower(shelf) = 'currently-reading' THEN 1 ELSE 0 END) AS reading,
                  sum(CASE WHEN lower(shelf) = 'partly-read' THEN 1 ELSE 0 END) AS resume
           FROM t0_book`);
        const [m] = await q(env,
          `SELECT sum(CASE WHEN lower(collection) = 'want-to-make' THEN 1 ELSE 0 END) AS make,
                  sum(CASE WHEN collection IN ('Gift Ideas','Shopping') THEN 1 ELSE 0 END) AS buy
           FROM t0_raindrop`);
        return {
          rows: [],
          kinds: [
            { kind: "read", n: b?.to_read ?? 0, source: "reading log shelf" },
            { kind: "reading", n: b?.reading ?? 0, source: "reading log shelf" },
            { kind: "resume", n: b?.resume ?? 0, source: "reading log shelf" },
            { kind: "make", n: m?.make ?? 0, source: "raindrop collection" },
            { kind: "buy", n: m?.buy ?? 0, source: "raindrop collection" },
          ],
          note: "no kind given — these are the piles; call again with one",
          gap: WATCH_GAP,
        };
      }

      if (SHELVES[kind]) {
        const shelves = SHELVES[kind];
        const by = dated("date_added");
        const rows = await q(
          env,
          // date_added arrives in two shapes from Goodreads exports
          // ('2026-08-16' and '2025-10-24T00:00:00'), so every comparison and
          // every emitted date goes through substr — an unnormalised >= would
          // silently drop the T-suffixed rows.
          `SELECT title, book_author AS author, shelf,
                  substr(date_added,1,10) AS queued, avg_rating
           FROM t0_book
           WHERE lower(shelf) IN (${shelves.map(() => "?").join(",")})
             AND (? IS NULL OR lower(title) LIKE ? OR lower(COALESCE(book_author,'')) LIKE ?)
             AND (? IS NULL OR substr(date_added,1,10) >= ?)
           ORDER BY ${by.sql}, title, id
           LIMIT ?`,
          ...shelves,
          like, like, like,
          since ?? null, since ?? "",
          probe(ctx)
        );
        const [tot] = await q(env,
          `SELECT count(*) AS n, min(substr(date_added,1,10)) AS oldest
           FROM t0_book WHERE lower(shelf) IN (${shelves.map(() => "?").join(",")})`,
          ...shelves);
        return {
          ...ordered(cap(rows, ctx), by),
          scope: `${tot?.n ?? 0} on this shelf, oldest queued ${tot?.oldest ?? "?"}`,
          // my_rating is 0 across every unread row, so it is omitted rather
          // than emitted as a zero an assistant would read as a verdict.
          notes: "avg_rating is Goodreads' crowd score, not the owner's — they have not read these",
          gap: WATCH_GAP,
        };
      }

      if (COLLECTIONS[kind]) {
        const cols = COLLECTIONS[kind];
        const by = dated("created");
        const rows = await q(
          env,
          `SELECT title, url, platform, collection, nullif(note,'') AS note,
                  substr(created,1,10) AS queued
           FROM t0_raindrop
           WHERE collection IN (${cols.map(() => "?").join(",")})
             AND (? IS NULL OR lower(title) LIKE ? OR lower(COALESCE(tags,'')) LIKE ?)
             AND (? IS NULL OR substr(created,1,10) >= ?)
           ORDER BY ${by.sql}, title, id
           LIMIT ?`,
          ...cols,
          like, like, like,
          since ?? null, since ?? "",
          probe(ctx)
        );
        const [tot] = await q(env,
          `SELECT count(*) AS n FROM t0_raindrop WHERE collection IN (${cols.map(() => "?").join(",")})`,
          ...cols);
        return {
          ...ordered(cap(rows, ctx), by),
          scope: `${tot?.n ?? 0} in ${cols.join(" + ")}`,
          // 'want-to-make' holds 9 items against 285 untagged Pinterest saves
          // and a wall of TikToks. Reporting 9 as the making backlog without
          // this would understate it by an order of magnitude.
          ...(kind === "make"
            ? { notes: "only what was filed into want-to-make; most making references sit unfiled in the pinterest and tiktok saves — try saves(platform:'pinterest')" }
            : {}),
          gap: WATCH_GAP,
        };
      }

      return {
        rows: [],
        error: `unknown kind '${kind}'`,
        kinds: ["read", "reading", "resume", "make", "buy"],
        gap: WATCH_GAP,
      };
    },
  },

  recent_topics: {
    class: "dialogue", domain: "mind", kind: "event",
    reads: ["t0_attention_thread"],
    description:
      "For 'what has been on their mind lately', 'what are they working through this week or month', and 'when did they start thinking about X'. Threads of thinking that ran across their chats and days, newest-touched first, each with how many chats touched it, when it was first and last touched, where it stands now and how it moved. `touches` is the signal a title cannot carry: twelve chats is a preoccupation, one is a passing look. A copy taken nightly, so it can trail the last few hours; for what is live this very hour, ask the attention-threads database in Notion directly. Summaries and moves are machine-written from the chats: report them as a summary, never quote them as the owner's words. Each thread carries `chats`, claude.ai links to the conversations behind it, for when the owner wants the chat itself back rather than its summary. For what they WROTE on a topic, use notes_on.",
    schema: {
      type: "object",
      properties: {
        topic: { type: "string", description: "Match against the thread's title, summary or moves." },
        since: { type: "string", description: "ISO date; only threads touched on or after it." },
        min_touches: { type: "number", description: "Only threads at least this many chats touched." },
        order: { type: "string", description: "recent (default, last touched first) | touches (most-touched first) | started (newest first-seen first)" },
        full: { type: "boolean", description: "Return every dated move and every chat link, rather than the latest move and the last five chats." },
      },
    },
    async run(env, { topic, since, min_touches, order, full }, ctx) {
      const like = topic ? likeOf(topic) : null;
      const by = {
        touches: "touches DESC, last_touched DESC",
        started: "first_seen DESC, last_touched DESC",
      }[order] ?? "last_touched DESC, touches DESC";
      const rows = await q(
        env,
        `SELECT title, substr(last_touched,1,10) AS last_touched,
                substr(first_seen,1,10) AS first_seen, touches, load,
                substr(COALESCE(summary,''), 1, 300) AS summary,
                COALESCE(moves,'') AS moves, COALESCE(chats,'') AS chats
         FROM t0_attention_thread
         WHERE (? IS NULL OR lower(title) LIKE ? OR lower(COALESCE(summary,'')) LIKE ?
                          OR lower(COALESCE(moves,'')) LIKE ?)
           AND (? IS NULL OR substr(last_touched,1,10) >= ?)
           AND (? IS NULL OR touches >= ?)
         ORDER BY ${by}, id
         LIMIT ?`,
        like, like, like, like,
        since ?? null, since ?? "",
        min_touches ?? null, min_touches ?? 0,
        probe(ctx)
      );
      const today = new Date().toISOString().slice(0, 10);
      const days = (d) => d ? Math.round((Date.parse(today) - Date.parse(d)) / 86400000) : null;
      const shaped = rows.map((r) => {
        const moves = r.moves.split("\n").map((m) => m.trim()).filter(Boolean);
        const chats = chatLinks(r.chats);
        const { moves: _m, chats: _c, ...rest } = r;
        return {
          ...rest,
          days_since_touched: days(r.last_touched),
          ...(full ? { moves } : { latest_move: moves.at(-1) ?? null, move_count: moves.length }),
          chat_count: chats.length,
          chats: full ? chats : chats.slice(-5),
        };
      });
      const [span] = await q(env,
        `SELECT count(*) AS n, max(substr(last_touched,1,10)) AS newest FROM t0_attention_thread`);
      return {
        ...cap(shaped, ctx),
        scope: `${span?.n ?? 0} threads, most recently touched ${span?.newest ?? "?"}`,
        voice: "titles, summaries and moves are machine-written from the owner's chats — a summary of their thinking, not their words",
        ...(rows.length === 0 && topic
          ? { note: `no thread matching '${topic}' — for what they have written about it, try notes_on` }
          : {}),
      };
    },
  },

  thread: {
    class: "dialogue", domain: "mind", kind: "text",
    reads: ["t0_chat", "t0_chat_topic"],
    description:
      "One conversation. `include` chooses what comes back: 'conclusion' (where the owner landed, verbatim), 'turns' (only what THEY typed), 'dialogue' (both sides interleaved, speaker-tagged), or 'both' (default: conclusion + owner turns). Prefer 'dialogue' when those turns read as questions or fragments \u2014 45% of them are under 80 chars and answer something you cannot otherwise see. Lines tagged assistant are another model's output: context for reading the owner, not verified fact, and never quote them as the owner's.",
    schema: {
      type: "object",
      properties: {
        topic: { type: "string", description: "Thread title, or what it was about." },
        include: { type: "string", description: "conclusion | turns | both (default both)" },
      },
      required: ["topic"],
    },
    async run(env, { topic, include }, ctx) {
      const want = include || "both";
      const like = likeOf(topic || "");
      const [hit] = await q(
        env,
        `SELECT title, landed, turns, his_turns, last_seen
         FROM t0_chat_topic
         -- Widened with recent_topics, and for the same reason. This param has
         -- always been documented as "thread title, or what it was about", and
         -- until now only the first half was true. Title matches still win —
         -- the ORDER BY puts them first — so naming a thread outright returns
         -- that thread, not one that merely mentions it in passing.
         --
         -- \`summary\` is not read (ADR-0040). It was a small
         -- model's third-person account of the owner's side of the chat; the
         -- column still exists in the projection, always NULL, only so a worker
         -- deployed before this one keeps working.
         WHERE lower(title) LIKE ?
            OR lower(COALESCE(landed, '')) LIKE ?
         ORDER BY (lower(title) LIKE ?) DESC, turns DESC LIMIT 1`,
        like, like, like
      );
      if (!hit) return { rows: [], note: "no thread matched — try recent_topics to see what exists" };

      const out = {
        title: hit.title,
        when: hit.last_seen,
        turns: hit.turns,
        his_turns: hit.his_turns,
      };
      if (want !== "turns") {
        // The owner's own closing words, and nothing written about them. A
        // machine distillation used to ride beside this; it was retired
        // (ADR-0040) because it described the owner in a model's voice.
        out.landed = hit.landed || null;
      }

      if (want === "dialogue") {
        // Interleaved and speaker-tagged. Owner turns are often questions —
        // returning them alone reads as a list of half-thoughts and invites a
        // reader to reconstruct the missing half by guessing.
        const turns = await q(
          env,
          `SELECT turn, channel, text FROM t0_chat
           WHERE title = ? ORDER BY CAST(turn AS INTEGER) LIMIT 400`,
          hit.title
        );
        const lines = turns.map(
          (t) => `${t.channel === "his" ? (env.OWNER_LABEL || "owner") : "assistant"}: ${t.text || ""}`
        );
        // Set before budgeting: the note is part of the row it has to fit in.
        out.dialogue_note =
          "lines tagged assistant are another model's output — context, not fact, and not the owner's words";
        const kept = fitInto(out, "dialogue", lines, TURN_NOTE_SAMPLE);
        out.dialogue = kept;
        if (kept.length < turns.length) {
          out.note = `${kept.length} of ${turns.length} turns shown \u2014 ask about a narrower part`;
        }
        return cap([out], ctx);
      }

      if (want !== "conclusion") {
        // Owner turns are short (176 chars average), so a thread's whole side
        // usually fits. Ordered, and capped by the same budget as everything
        // else rather than by a turn count, because thread lengths vary 100x.
        const turns = await q(
          env,
          `SELECT turn, text FROM t0_chat
           WHERE title = ? ORDER BY CAST(turn AS INTEGER) LIMIT 200`,
          hit.title
        );
        const kept = fitInto(out, "his_words", turns.map((t) => t.text || ""), TURN_NOTE_SAMPLE);
        out.his_words = kept;
        if (kept.length < turns.length) {
          out.note = `${kept.length} of ${turns.length} of the owner's turns shown — ask about a narrower part`;
        }
      }
      return cap([out], ctx);
    },
  },

  taste_summary: {
    class: "derived", domain: "*", kind: "judgement",
    reads: ["t0_taste_derived", "t0_beer"],
    // `beer` is computed here and reads nothing else; the two stored documents
    // read nothing else either. An unrecognised kind grades on both, which is
    // the tightest reading and the right one for a typo.
    readsFor: ({ kind }) =>
      kind === "beer" ? ["t0_beer"]
      : kind === "dining" || kind === "clusters" ? ["t0_taste_derived"]
      : ["t0_taste_derived", "t0_beer"],
    description:
      "Read this before quoting ANY rating number: a restaurant 9.9 or a beer 3.75 means nothing without its scale. Derived summaries of the owner's taste: how their rating scales actually behave, and the clusters their loved items fall into. Read the dining one BEFORE interpreting any restaurant rating \u2014 that 0-10 scale has a median of 8.1, so an 8 is average, not a rave. The beer one does the same job for the 0-5 beer scale and is computed from the check-in log rather than mirrored from anywhere, so it is always current: median, deciles, and the count at every quarter step the record actually uses.",
    schema: {
      type: "object",
      properties: { kind: { type: "string", description: "dining | clusters | beer" } },
    },
    async run(env, { kind }, ctx) {
      // `beer` is the one kind that is not a stored document. Nothing upstream
      // writes it: `t0_taste_derived` is a mirror of a foreign system's output,
      // and that system has never seen the beer log. The distribution it would
      // need is sitting in D1, so the calibration is computed from the record
      // it calibrates rather than waiting on a file nobody is writing.
      if (kind === "beer") {
        const doc = await beerCalibration(env);
        return doc ? cap([doc], ctx) : { rows: [], note: "no beer ratings are published here" };
      }

      // The two halves are now independently held-able: ADR-0020 offers this
      // tool when EITHER zone is served, so the stored documents may simply not
      // be in the bundle. That is an absent table rather than an empty one, and
      // it is the only failure swallowed here — a computed answer must not be
      // taken down by a mirror this instance chose not to publish.
      const derived = await q(
        env,
        kind
          ? `SELECT kind, text FROM t0_taste_derived WHERE kind = ?`
          : `SELECT kind, text FROM t0_taste_derived`,
        ...(kind ? [kind] : [])
      ).catch(() => []);

      const rows = [...derived];
      if (!kind) {
        const doc = await beerCalibration(env);
        if (doc) rows.push(doc);
      }
      if (!rows.length) {
        return { rows: [], note: kind ? `no taste summary called '${kind}'` : "no taste summaries are published here" };
      }
      // These are documents, not row sets: one is ~6KB and truncating it mid
      // table would drop exactly the calibration it exists to convey. Return one
      // at a time rather than clipping both.
      if (!kind && rows.length > 1) {
        return {
          rows: rows.map((r) => ({ kind: r.kind, chars: r.text.length })),
          note: "ask for one by kind — these are documents, and clipping them loses the point",
        };
      }
      return cap(rows, ctx);
    },
  },

  places: {
    class: "authored", domain: "table", kind: "entity",
    reads: ["t1_visits"],
    description:
      "For 'where should I eat', 'restaurants I've liked in a neighbourhood', 'which of these Restaurant Week spots would I like', and dietary fit across places they have actually been. Restaurants only: bars and shops live in `facets` (by:'venue'), and there is no want-to-try list here. Restaurants the owner has been to, with their own notes and ratings. Filter by city or cuisine. Best-rated first on their own 0-10 scale, which runs high \u2014 read taste_summary(kind:'dining') before calling an 8 praise. Pass order='recent' for where they have been eating lately; every row now carries the date of the visit.",
    schema: {
      type: "object",
      properties: {
        city: { type: "string" },
        cuisine: { type: "string" },
        order: { type: "string", description: "rated (default, highest first) | recent" },
      },
    },
    async run(env, { city, cuisine, order }, ctx) {
      // The rating is TEXT \u2014 it comes off a CSV column and lands in D1 as one \u2014
      // so `ORDER BY rating DESC` was a lexical sort: '9.5' above '9' above
      // '8.5' above '10'. Every perfect score sat near the bottom of a list
      // sold as best-first, and `ratings(medium:'restaurants')`, which does cast,
      // disagreed with this tool about the same meal.
      const score = "CAST(nullif(rating,'') AS REAL)";
      const by = ordering(order, {
        rated:  `${score} DESC, created DESC`,
        recent: `created DESC, ${score} DESC`,
      });
      const rows = await q(
        env,
        // The visit date was in the row and never returned, so an assistant
        // could not tell a place they loved last month from one they loved in
        // 2019 \u2014 which is most of what "where should we eat" turns on.
        `SELECT restaurant, city, neighborhood, cuisine_1, rating,
                substr(created,1,10) AS visited, notes
         FROM t1_visits
         WHERE (? IS NULL OR lower(city) = lower(?))
           AND (? IS NULL OR lower(cuisine_1) = lower(?))
         ORDER BY ${by.sql}, id LIMIT ?`,
        city ?? null, city ?? null, cuisine ?? null, cuisine ?? null, probe(ctx)
      );
      return ordered(cap(rows, ctx), by);
    },
  },
  /**
   * The four project tools. The workshop was the one large pile this surface
   * could not see: an assistant could quote the notes ABOUT a project and not
   * know whether it had been touched since spring, or that it existed at all.
   *
   * The store holds prose and metadata only — READMEs, ADRs, commit subjects,
   * TODO markers. No source code is captured at any layer, so a reader that
   * offers to review the code from here is offering something that does not
   * exist. Every description below says so, because the tool list is the only
   * thing a client reads before deciding what this server can do.
   */
  projects: {
    class: "possession", domain: "workshop", kind: "entity",
    reads: ["t1_project", "t1_project_commit"],
    description:
      "The owner's repos — what they are building, what they set down, and what each one claims to be. `status` is heat, not judgement: active (commit in 21 days), warm (90), stalled (a year), dormant (older, which includes everything that simply shipped). Repos filed under a group like 'hiatus' were deliberately set aside — that is deliberate shelving, not a guess. Call with no arguments for the shape of the workshop: the status counts plus what has actually been worked on, ranked by commits in the last 90 days rather than by last-commit date, because half these repos were git-init'd the same week and recency alone floats a one-commit import above a year of work. Prose and metadata only — no source code is in this store.",
    schema: {
      type: "object",
      properties: {
        topic: { type: "string", description: "Match against name, description or language." },
        status: { type: "string", description: "active | warm | stalled | dormant" },
        group: { type: "string", description: "The folder it is filed under, e.g. 'hiatus'." },
        order: { type: "string", description: "worked (default, commits in 90d) | recent | biggest" },
      },
    },
    async run(env, { topic, status, group, order }, ctx) {
      const like = topic ? likeOf(topic) : null;
      const since = new Date(Date.now() - 90 * 86400000).toISOString().slice(0, 10);

      // Bound, not interpolated. `since` is derived from the clock rather than
      // from the caller, so this is not injectable today — but it was the only
      // value in this file spliced into SQL as text, and the header above says
      // the tool surface is the security boundary. The placeholder is first in
      // both statements below because SQLite binds by position in the SQL text
      // and this subquery sits in the FROM clause, ahead of every filter.
      const RECENT = `(SELECT repo, count(*) AS n FROM t1_project_commit
                       WHERE substr(committed_at,1,10) >= ? GROUP BY repo)`;

      if (!topic && !status && !group) {
        const bands = await q(env,
          `SELECT status, count(*) AS n FROM t1_project GROUP BY status ORDER BY n DESC`);
        const hot = await q(env,
          `SELECT p.name, p.slug, p.status, c.n AS commits_90d, p.description
           FROM t1_project p JOIN ${RECENT} c ON c.repo = p.slug
           ORDER BY c.n DESC LIMIT 8`,
          since);
        return {
          ...cap(hot, ctx),
          statuses: bands,
          note: "no filter given — these are the status bands and the repos with the most commits in the last 90 days; call again with topic, status or group",
        };
      }

      // Named `worked` because that is what the schema advertises. It was the
      // fall-through of a chain that accepted anything and silently meant
      // commits-in-90d, so order='newest' \u2014 a reasonable guess, and not a name
      // this tool has \u2014 came back ranked by heat with nothing saying so.
      const by = ordering(order, {
        worked:  "coalesce(c.n, 0) DESC, p.last_commit DESC",
        recent:  "p.last_commit DESC",
        biggest: "p.commit_count DESC",
      });

      const rows = await q(
        env,
        `SELECT p.name, p.slug, p.grouping AS filed_under, p.github, p.status,
                p.description, p.languages, p.commit_count,
                coalesce(c.n, 0) AS commits_90d,
                substr(p.last_commit,1,10) AS last_commit, p.doc_count
         FROM t1_project p LEFT JOIN ${RECENT} c ON c.repo = p.slug
         WHERE (? IS NULL OR lower(p.name) LIKE ? OR lower(p.description) LIKE ?
                            OR lower(p.languages) LIKE ?)
           AND (? IS NULL OR p.status = ?)
           AND (? IS NULL OR lower(p.grouping) = lower(?))
         ORDER BY ${by.sql}, p.id LIMIT ?`,
        since,
        like, like, like, like, status ?? null, status ?? null,
        group ?? null, group ?? null, probe(ctx)
      );
      return ordered(cap(rows, ctx), by);
    },
  },

  project_activity: {
    class: "revealed", domain: "workshop", kind: "event",
    reads: ["t1_project_commit"],
    description:
      "For 'what have I been working or coding on', 'what did I do last week' and 'reconstruct my week'. One call covers every repo; use it instead of running `git log` in a local checkout, which sees one repo. What the owner actually worked on, dated — commit subjects from their own repos. This is the closest thing in the store to a work log, and unlike their notes it cannot be stale: a commit is written at the moment of the work. Use it to answer what they have been doing lately, when a project came alive or died, or what was happening around a date. With no repo it returns per-repo totals for the window; with a repo it returns the subjects themselves. Subjects only — never a diff, and no source code is in this store.",
    schema: {
      type: "object",
      properties: {
        repo: { type: "string", description: "Repo name or slug, e.g. 'warehouse' or 'hiatus/mosaic'." },
        from: { type: "string", description: "ISO date. Defaults to 30 days ago." },
        to: { type: "string", description: "ISO date, inclusive. Defaults to today." },
      },
    },
    async run(env, { repo, from, to }, ctx) {
      const start = from ?? new Date(Date.now() - 30 * 86400000).toISOString().slice(0, 10);
      const end = to ?? new Date().toISOString().slice(0, 10);

      if (!repo) {
        const rows = await q(
          env,
          `SELECT c.repo, count(*) AS commits,
                  min(substr(c.committed_at,1,10)) AS first,
                  max(substr(c.committed_at,1,10)) AS last
           FROM t1_project_commit c
           WHERE substr(c.committed_at,1,10) BETWEEN ? AND ?
           GROUP BY c.repo ORDER BY commits DESC, c.repo LIMIT ?`,
          start, end, probe(ctx)
        );
        return {
          ...cap(rows, ctx),
          window: { from: start, to: end },
          note: rows.length ? "per-repo totals — ask again with a repo for the subjects" : "no commits in this window",
        };
      }

      const like = likeOf(repo);
      const rows = await q(
        env,
        `SELECT c.repo, substr(c.committed_at,1,10) AS date, c.subject
         FROM t1_project_commit c
         WHERE (lower(c.repo) = lower(?) OR lower(c.repo) LIKE ?)
           AND substr(c.committed_at,1,10) BETWEEN ? AND ?
         ORDER BY c.committed_at DESC, c.id LIMIT ?`,
        repo, like, start, end, probe(ctx)
      );
      return { ...cap(rows, ctx), window: { from: start, to: end } };
    },
  },

  project_docs: {
    class: "authored", domain: "workshop", kind: "text",
    reads: ["t1_project_doc"],
    description:
      "For 'where does <project> stand', 'update the roadmap or plan for X' and 'did I already decide this'. Read it before writing any plan, roadmap or summary of one of their projects. The prose those repos carry: READMEs, CONTEXT glossaries, architecture decision records and plan documents. This is where a project states what it is FOR and why it was built the way it was — an ADR is the owner arguing with themselves and recording who won, which is the same category of writing as their notes and usually more decided. Search by topic to find which project already settled a question, or pass a repo to read what it says about itself. Returns matching excerpts; ask with full=true and a title to read one whole document.",
    schema: {
      type: "object",
      properties: {
        topic: { type: "string", description: "Match against document title or body." },
        repo: { type: "string", description: "Repo name or slug." },
        kind: { type: "string", description: "readme | context | adr | plan | claude | doc" },
        full: { type: "boolean", description: "Return one whole document rather than excerpts." },
      },
    },
    async run(env, { topic, repo, kind, full }, ctx) {
      const like = topic ? likeOf(topic) : null;
      const rlike = repo ? likeOf(repo) : null;

      const rows = await q(
        env,
        `SELECT repo, path, kind, title, body, chars
         FROM t1_project_doc
         WHERE (? IS NULL OR lower(title) LIKE ? OR lower(body) LIKE ?)
           AND (? IS NULL OR lower(repo) = lower(?) OR lower(repo) LIKE ?)
           AND (? IS NULL OR kind = ?)
         ORDER BY CASE kind WHEN 'context' THEN 0 WHEN 'readme' THEN 1
                            WHEN 'adr' THEN 2 ELSE 3 END, repo, path, id
         LIMIT ?`,
        like, like, like, rlike ? repo : null, repo ?? null, rlike,
        kind ?? null, kind ?? null, full ? 1 : probe(ctx)
      );

      if (full) {
        // One document whole. Excerpting an ADR is how you end up quoting the
        // option that was rejected: the decision is at the bottom, the alternatives
        // are in the middle, and a keyword hit lands anywhere.
        if (!rows.length) return { rows: [], note: "no document matched" };
        return cap([rows[0]], ctx);
      }

      // Excerpt around the hit rather than shipping bodies. A CONTEXT.md is
      // 8KB and the byte cap would otherwise spend the whole answer on one file.
      const out = rows.map((r) => {
        const body = r.body ?? "";
        const at = like ? body.toLowerCase().indexOf(topic.toLowerCase()) : 0;
        const from = Math.max(0, (at < 0 ? 0 : at) - 200);
        const excerpt = body.slice(from, from + 700).replace(/\s+/g, " ").trim();
        return {
          repo: r.repo, path: r.path, kind: r.kind, title: r.title,
          chars: r.chars,
          excerpt: (from > 0 ? "…" : "") + excerpt + (from + 700 < body.length ? "…" : ""),
        };
      });
      return {
        ...cap(out, ctx),
        note: "excerpts — ask again with full=true and a narrower repo/kind to read one whole",
      };
    },
  },

  project_open: {
    class: "intent", domain: "workshop", kind: "pointer",
    reads: ["t1_project_open"],
    description:
      "What is visibly unfinished in those repos: TODO and FIXME markers left in code, unchecked items in plan documents, and files sitting uncommitted. Useful for 'what could I pick up' and for reading intent — a marker is a note written to oneself at the moment of choosing not to do something. Treat it as a trail, not a backlog: nobody prunes these, so an old marker may name work that was done another way. With no repo it returns where the unfinished work is concentrated. Paths and marker text only, never file contents.",
    schema: {
      type: "object",
      properties: {
        repo: { type: "string", description: "Repo name or slug." },
        kind: { type: "string", description: "marker | unchecked | uncommitted" },
      },
    },
    async run(env, { repo, kind }, ctx) {
      if (!repo) {
        const rows = await q(
          env,
          `SELECT o.repo, count(*) AS open_items,
                  sum(CASE WHEN o.kind = 'marker' THEN 1 ELSE 0 END) AS markers,
                  sum(CASE WHEN o.kind = 'unchecked' THEN 1 ELSE 0 END) AS unchecked,
                  sum(CASE WHEN o.kind = 'uncommitted' THEN 1 ELSE 0 END) AS uncommitted
           FROM t1_project_open o
           WHERE (? IS NULL OR o.kind = ?)
           GROUP BY o.repo ORDER BY open_items DESC, o.repo LIMIT ?`,
          kind ?? null, kind ?? null, probe(ctx)
        );
        return { ...cap(rows, ctx), note: "where unfinished work sits — ask again with a repo for the items" };
      }

      const like = likeOf(repo);
      const rows = await q(
        env,
        `SELECT repo, kind, path, line, text
         FROM t1_project_open
         WHERE (lower(repo) = lower(?) OR lower(repo) LIKE ?)
           AND (? IS NULL OR kind = ?)
         ORDER BY CASE kind WHEN 'unchecked' THEN 0 WHEN 'marker' THEN 1 ELSE 2 END, path, line, id
         LIMIT ?`,
        repo, like, kind ?? null, kind ?? null, probe(ctx)
      );
      return cap(rows, ctx);
    },
  },
};
