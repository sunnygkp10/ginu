# vori-site

The marketing site. A static build: `pnpm --dir vori-site build` produces two
output directories and no server.

    dist/        the site, built for whichever host {origin} names
    dist-apex/   the apex holding page, built for the apex

It is a separate build and it inherits nothing from any other package in this
repository: not a type scale, not a component library, not a token set. A grep
for another package's name inside this directory is expected to return
nothing. The site lives in this repository for one reason: the build reads
`docs/info-panel-copy.md`, so the user guide cannot drift from the app's own
help text.

## Commands

    pnpm --dir vori-site build     lints, builds both outputs, checks both
    pnpm --dir vori-site dev       the dev server, for the site only
    pnpm --dir vori-site lint      the source checks on their own
    pnpm --dir vori-site test      every check, and proof that each one fires
    pnpm --dir vori-site verify:home    all-route browser audit of the built output
    node vori-site/scripts/verify-motion.mjs    motion, layout and fallback audit

`build` is the only thing a deploy runs. It fails on anything below; none of
these is a warning.

## The three rules every page inherits

**No host in the source.** Every absolute URL derives from `{origin}` in
`entity.json`, through `src/lib/urls.mjs`. Moving the site to another
host is one edit to that file plus a rebuild: the canonical links, the social
URLs, the sitemap, `robots.txt`, the feed and the noindex all follow the token.
`scripts/lint-host-literal.mjs` reads the hosts from `entity.json` and fails
the build if one is typed into `src/`. Exceptions go
in `scripts/allow/host-literals.txt` by line, never by pattern.

**No entity string in the source.** The provider is four tokens from
`entity.json`, rendered by `src/components/ProviderBlock.astro`. An unresolved
`{entity_name}` fails the build. An empty `{entity_status}` drops its brackets.
An unresolved address, company number or VAT number **drops its whole line** —
never a blank, never a dash, never "TBC". Do not build a layout that needs
those lines to be there.

**Nothing typed that is data.** Versions, sizes, checksums, minimum OS,
hardware labels, release dates and platform availability come from the manifest
through `src/lib/manifest.mjs`. A field that does not resolve **refuses** and
names itself, rather than defaulting wider. The manifest comes from
`manifest_url` in `entity.json`. Without it the build reads
`fixtures/manifest.json`, and `fixtures/manifest-empty.json` is the empty
state.

## Tokens

`entity.json` is the only file that carries a host or a provider string.

| Token | Today | Rule when it does not resolve |
|---|---|---|
| `origin` | `https://ginu.ai`, the same as `apex_origin` | the build fails |
| `apex_origin` | `https://ginu.ai` | the build fails |
| `entity_name` | `Ginu` | the build fails |
| `entity_status` | empty | the brackets go with it |
| `registered_address` | `United Kingdom` | the line does not render |
| `support_email` | `support@ginu.ai` | its segment is omitted |
| `company_number`, `registered_in`, `vat_number` | empty | the line does not render |
| `manifest_url` | `https://ginu.ai/releases/manifest.json`. Unset reads the fixture, and the releases page says nothing is published | the build fails if it is unreachable |

A surface that cannot be honest without a token calls `requireToken(name, why)`
and refuses. Nothing renders a placeholder.

The legal documents draw on one more file. `legal-facts.json`
carries what a running service actually does — the access-log fields and the
30-day lifecycle rule that deletes them, where the log bucket sits, where the
relay runs — and it is the only place the activity table's numbers come from. An
**empty value means the fact is not established**: `resolveBody` in
`src/lib/legal-tokens.mjs` drops the line that needed it rather than rendering a
blank or a guess, and `test/legal.test.mjs` refuses a token that resolves from
nowhere. Fill an empty value only with a fact you can point at, and delete the
line from the notice's own list of outstanding gaps in the same edit.

## Adding a page

1. Use `src/layouts/SitePage.astro` for a standard content page. It provides the shared header, footer and reading layout.
2. Render inside `src/layouts/BaseLayout.astro`. It owns the canonical link, the
   social meta, the robots tag, the skip link, the single `<main>` and the
   footer's provider block. Pass `title`, and `description` when the page has
   one.
3. `src/pages/faq.astro` becomes `/faq`, served from
   `dist/faq/index.html`. Clean URLs are the output format, not a server
   rewrite.
4. Size text by naming a role — `class="t-lede"`, or
   `font-size: var(--text-lede)` inside a scoped style block. The roles live in
   `src/styles/type.css` and that is the one file in the package allowed a
   literal size. The scale is one base and one ratio; a role is a step or a
   clamp between two steps, and the lint checks the arithmetic. Time a
   transition or animation with a token from `src/styles/motion.css`
   (`var(--dur-…)` or `var(--loop-…)`); that is the one file allowed a literal
   duration.
5. Keep scripts to the allowance in `scripts/allow/scripts.json`: at most two
   self-hosted module scripts on any site page (the shared mobile menu and
   Astro's prefetch), and none on the apex holding page. Every page must be
   complete without JavaScript. The build enforces the allowance against the
   built HTML.

## The two outputs

`src/` builds `dist/`; `src-apex/` builds `dist-apex/`. Both are produced by one
`pnpm build`, they are deployed to different distributions, and the build fails
if a page of the site turns up in the apex output. The holding page may import
anything from `src/` — it is the same visual language — but it is one screen
with no navigation, no feature claim, no download control and no sign-up.

Which output is indexable is decided by the origin alone: a build is indexable
only when `origin` equals `apex_origin`. Everything else — the beta host, a
preview, localhost — gets `X-Robots-Tag` in `dist/_headers`, a
`<meta name="robots" content="noindex, nofollow">` on every page and a
`robots.txt` that disallows everything. The apex gets a sitemap instead. This is
day one, not a pre-promotion cleanup: a beta host that accumulates links
competes with the real site for the product's own name, and de-indexing a host
with links takes months.

## Checks, and the proof that each one fires

| Check | Fails on |
|---|---|
| `scripts/lint-host-literal.mjs` | a host written into the source |
| `scripts/lint-source-hygiene.mjs` | a version, a corporate suffix, an address, a date or a platform flag |
| `scripts/lint-type.mjs` | a literal font size outside the scale file; a step in the scale file that is not base × ratio^n; a role that is not built from steps |
| `scripts/lint-motion.mjs` | a literal duration in a transition or animation outside `src/styles/motion.css` |
| `scripts/check-unexpected-script.mjs` | more scripts on a page than `scripts/allow/scripts.json` allows |
| `scripts/check-output-layout.mjs` | an output that is not the clean-URL layout |
| `scripts/check-two-outputs.mjs` | the site and the holding page mixing |
| `src/lib/legal.mjs` | two legal files claiming one version; an `effective` status with no date |

Every one of them has a test that plants the violation and proves the check
fires — `test/lints.test.mjs`, `test/unexpected-script.test.mjs` and
`test/build.test.mjs`. A check with no proof that it fires is a comment. Add
the test in the same commit as the check.

## Review and contracts

`pnpm --dir vori-site verify:home` audits the actual static output across all routes, at desktop and 390 px, with JavaScript on and off. It writes screenshots and `review/verification.json`. Browser execution requires a local port and Playwright Chromium.

`node vori-site/scripts/verify-motion.mjs` checks pause/play against rendered frames, WebGL loss and unavailable-WebGL fallbacks, every feature tab and platform choice, home popovers, the apex output, and fresh local page loads. It writes `review/motion-verification.json` and the nine-frame conversation storyboard. Its performance numbers are local lab measurements, not field Core Web Vitals.

`node vori-site/scripts/make-review.mjs` refreshes the brand specimen and storyboard HTML in `review/`.

Build hosts also need Python 3: the guide extracts the app’s menu and keys from source without starting the app.
The legal documents are versioned in `src/legal/`. Terms v2 and privacy v2 are
in force; privacy v3 is a draft.
