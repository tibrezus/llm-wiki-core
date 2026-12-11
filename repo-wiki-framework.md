# Repo Wiki Framework

Normative framework for **generating and maintaining repository wikis** — the
`<project>.wiki` repositories attached to code repos on GitHub, GitLab, Forgejo
and Gitea. All four keep the wiki as a plain git repo (`<repo>.wiki.git`), so
one framework and one toolchain serve every forge.

**Canonical source:** this file (module root, beside `llm-wiki.md`). Instances
may render a queryable copy under `wiki/guides/repo-wiki-framework.md`; the
`instance/AGENTS.md` rule makes reading this file mandatory at the start of
every repo-wiki session, so the framework is available and reproduced on every
session whether or not a copy exists.

## Scope

- **Applies to:** repository wikis — the per-project documentation layer
  attached to a code repo.
- **Does not apply to:** llm-wiki instances themselves (governed by
  `instance/AGENTS.md`). An instance is the *cross-repo knowledge base*; a
  repo wiki is the *intra-repo documentation layer*. Division of labor:
  code comments → repo wiki (intra-repo) → llm-wiki instance (cross-repo).
- **Provenance:** consolidated from the documentation-maintenance literature —
  Diátaxis content typology, a decade of architecture-knowledge-management
  practice, ADR adoption studies, docs-as-code structured authoring,
  staleness and doc↔code trace-link research, and agentic documentation
  maintenance. Worked example: the rhesadox repo wiki (`CI` hub + `CI-AUDIT`
  audit layer + generated `Architecture.md` registry appendix).

## The four page classes

Every page declares exactly one class as a header stamp (`> class: …`). The
class determines the rewrite policy and the compaction rule:

| Class | Typical pages | Rewrite policy | Compaction rule |
|---|---|---|---|
| **generated** | registries, graphs, API snapshots | regenerate from source; never hand-edit | none needed — regeneration *is* compaction |
| **decision** | ADRs, owner rulings | frozen once accepted; superseded by a new record that names its predecessor | never summarize away — decisions are the archive |
| **evergreen** | design overviews, doctrine, domain hubs, runbooks | maintained current: rewrite in place, delete superseded content | consolidation is the job — durable lessons are folded in; pointers point out |
| **journal** | dated incident/outcome entries, research logs | append-only, strict chronological order | periodic promotion: durable lessons move to evergreen pages; entries shrink to pointer + lesson |

## The rituals

1. **Merge-time promotion (the journal tax).** Wiki sync happens at the moment
   a change lands in the code repo, never deferred. At sync time ask: does the
   entry record a durable rule or an event? Durable → fold into the evergreen
   page and shrink the journal entry to pointer + lesson. Event-only → append
   as-is.
2. **Scheduled critic pass.** A recurring job (main-repo CI or an agent
   session) clones `<repo>.wiki.git` and checks: links resolve; every page
   carries a class stamp; `Home` reaches every page in ≤2 hops; generated
   pages match their regeneration (byte-compare); a sample of evergreen claims
   still matches the code they describe. Output: a red job or an issue listing
   stale pages.
3. **Findability contract.** One entrypoint hub per domain (layering table →
   document map → operator/reference quick section → knowledge-base links),
   `Home` as the master map with fixed sections, one canonical name per
   concept, every page linked from its hub **in the commit that creates it**.
   The yardstick: a newcomer — human or agent — reaches any answer in ≤2 hops.
4. **Staleness contracts.** Volatile facts carry an explicit verify-live
   pointer to their source of truth, so pages degrade loudly instead of
   silently lying.

## Bounds

- **Index lists** — a list on Home or a hub stays under ~15 entries. More
  entries split into category pages (one category index per domain); the hub
  links categories, categories link pages — the ≤2-hop contract still holds.
  Huge lists of elements are never allowed: length is a findability debt.
- **Generated pages** — a generated page over ~1,500 rendered lines splits
  into sibling generated pages: an entry page carrying the views and the
  parts index, plus the parts, all written by the same generator and
  published as one unit. The generator owns every part (the cleanup list
  names each one). Worked example: rhesadox's Architecture entry +
  Architecture-Sources / Architecture-Model / Architecture-CI.
- **Journal entries** — a dated entry stays under ~40 lines; durable content
  promotes to evergreen pages at merge time.


## Mechanics (every forge)

- The wiki is a git repo everywhere: clone `<repo>.wiki.git`, edit markdown,
  push. GitHub, GitLab, Gitea and Forgejo are identical in this respect.
- Wiki repos run **no CI of their own** on any forge — the wiki lint job lives
  in the **main repo's pipeline** and clones the wiki. Minimal checklist:
  markdownlint + link check + class-stamp presence + hub coverage (≤2 hops) +
  generated freshness (byte-compare the regenerated artifacts).
- Never adopt a static-site generator to solve maintenance problems: the
  git-backed wiki already is docs-as-code; the failure mode is decay, not
  rendering.

## Bootstrap checklist (new repo wiki)

1. `Home` page: the master map, with a fixed section per domain plus meta.
2. Class stamps on every page from day one.
3. One hub per domain, following the entrypoint pattern (layering table →
   document map → quick section → knowledge-base links).
4. The generated layer wired to project CI (registries regenerate on push).
5. The wiki lint job added to the main repo's pipeline.
6. Naming convention fixed (prefixes by class: `adr-*`, dated journals, hubs
   as bare domain names).
7. The division of labor recorded: what lives in the repo wiki vs the
   llm-wiki instance (cross-repo concepts, the why).

## Agent contract (reproduction on every session)

- `instance/AGENTS.md` mandates reading this framework before any repo-wiki
  generation or maintenance task. The framework is reproduced by being
  **applied**, session after session — not by re-deriving it per instance.
- On **generation**: run the bootstrap checklist; stamp every page; wire the
  generated layer to project CI.
- On **maintenance**: apply the rituals; record what was promoted, linked, or
  left journal-only in the instance's `log.md`.
- Deviations from the framework are recorded, never silent.
