# <img src=".github/logo.svg" width="32" alt=""> pgrecon

[![CI](https://github.com/Muzzammil242/pgrecon/actions/workflows/ci.yml/badge.svg)](https://github.com/Muzzammil242/pgrecon/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/pgrecon.svg?cacheSeconds=3600)](https://pypi.org/project/pgrecon/)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

pgrecon is an open-source Oracle to PostgreSQL migration assessment and
schema conversion tool. It inventories an Oracle database from an
offline dump and runs a deterministic rule engine over it, reporting
the constructs that decide the real cost of a move:
package-level state, autonomous transactions, LONG columns, interval
partitioning, database links, and several dozen other things that
surface late and expensively when nobody looks for them first. The
same inventory drives an offline converter that emits PostgreSQL DDL
for everything it can prove and a named refusal for everything it
cannot.

pgrecon never connects to the database. A reviewable SQL*Plus script is
run by the DBA with a read-only account; only files cross the boundary.
The analysis side needs Python 3.11 or newer; the extraction side needs
nothing but SQL*Plus.

If it refuses something on your schema, open an issue with the residue
line, or say so in
[Discussions](https://github.com/Muzzammil242/pgrecon/discussions).
Anonymised is fine; residue never contains data. Anything in it gets
fixed within the week. Email works too: muzzammil@umaish.com.

## How it works

    pgrecon script   ->  extraction script, reviewed and run by the DBA
    dump folder      ->  pgrecon load    ->  local SQLite inventory
    inventory        ->  pgrecon report  ->  findings by severity
    inventory        ->  pgrecon convert ->  PostgreSQL DDL + residue
    inventory        ->  pgrecon flatten ->  packages as schemas + residue
    inventory        ->  pgrecon assessment -> graded HTML or PDF report

Every finding is produced by a rule with a stable id running a query
against the inventory. Same dump in, same findings out; nothing is
estimated by guesswork. DDL that fails to parse is itself recorded and
reported as a finding rather than silently skipped.

## Try it without an Oracle database

The repository bundles a real extraction dump, taken by the packaged
script from an Oracle XE 21c instance loaded with a deliberately nasty
schema (see [examples/dump_oracle21c](examples/dump_oracle21c)):

    git clone https://github.com/Muzzammil242/pgrecon
    cd pgrecon
    uv sync
    uv run pgrecon load examples/dump_oracle21c --db sample.db
    uv run pgrecon report --db sample.db

Output (excerpt):

    high    R-OBJ-01   LOOPBACK                    to //localhost:1521/XEPDB1 as RECON_TEST
    high    R-PART-01  SALES                       INTERVAL NUMTOYMINTERVAL(1, 'MONTH')
    high    R-PERF-02  SALES_AMOUNT_GIX            GLOBAL partitioned index on SALES
    high    R-PKG-01   PKG_LEDGER                  2 package-level declaration(s), first at line 2
    high    R-PKG-01   PKG_LEDGER (body)           1 package-level declaration(s), first at line 2
    high    R-SYS-01   ARCHIVE_NOTES               UTL_FILE (first at line 16)
    high    R-TRG-01   TRG_EMP_SAL_GUARD           on EMP
    high    R-TRG-02   TRG_EMP_AUDIT               PRAGMA AUTONOMOUS_TRANSACTION (first at line 5)
    high    R-TYPE-01  LEGACY_NOTES.BODY           LONG
    high    R-TYPE-07  LEGACY_REFS.SCAN_DOC        BFILE
    medium  R-OBJ-02   NIGHTLY_ROLLUP              scheduler job
    ...

    58 findings (10 high, 18 medium, 16 low, 14 info); effort points 77.7

Add `--remedies` to append what to do about each fired rule, or ask
about one directly: `uv run pgrecon explain R-PKG-01`.

## Assessing a real database

1. Generate the extraction script for the source version:

       pgrecon script --source-version 19

2. Hand `pgrecon_extract.sql` to the DBA. It is plain SQL*Plus, SELECT
   only, against dictionary views; it is meant to be read before it is
   run:

       sqlplus readonly_user@service @pgrecon_extract.sql SCHEMA_NAME

3. Load the returned dump folder and report:

       pgrecon load dump_dir --db inventory.db
       pgrecon report --db inventory.db
       pgrecon report --db inventory.db --format json > findings.json

   Pass -v to watch progress on stderr; loading parses every stored
   PL/SQL unit, which takes a few minutes on a large schema.

The extracting account needs SELECT_CATALOG_ROLE (or equivalent SELECT
grants on the dictionary views the script names).

### Character sets

Dumps are read as UTF-8. The script tells the DBA to set
`NLS_LANG=.AL32UTF8` before running it; when a dump was spooled in a
local code page anyway, pass it explicitly:

    pgrecon load dump_dir --encoding cp949

Bytes that do not decode degrade to replacement characters and leave a
warning in the inventory. A bad code page never crashes a load.

## Supported Oracle versions

| Source version     | Script                    | Status |
| ------------------ | ------------------------- | ------ |
| 11.2 and later     | `pgrecon script`          | Verified nightly in CI against Oracle XE 21c and Oracle Free 23ai |
| 9.2 through 11.1   | `pgrecon script --legacy` | Script verified nightly in CI against Oracle XE 11g; 9.2 to 11.1 servers by design, no containers exist |

The standard script needs a 12.2 or newer SQL*Plus client. The legacy
variant runs on the old sqlplus already sitting on the database host:
it uses no DBMS_METADATA and reconstructs DDL from the catalog, because
on old systems DBMS_METADATA is slow on tables when it works at all.
Both scripts carry runtime guards that stop with a clear message rather
than spool a broken dump, and `--source-version` picks the right
variant for you.

## What it checks

80 rules at present, each shipping with fixture tests:

| Category        | Rules | Among them |
| --------------- | ----- | ---------- |
| Environment     | 2     | character-set encoding decision, object grants to migrate |
| Data types      | 9     | LONG, XMLTYPE, ROWID and BFILE, SDO_GEOMETRY, BYTE-semantics strings, TIMESTAMP WITH LOCAL TIME ZONE |
| Storage         | 12    | interval partitioning, global temporary tables, IOTs, read-only tables, bitmap and function-based indexes |
| PL/SQL code     | 18    | autonomous transactions, dynamic SQL, FORALL, collection types, the empty-string NULL trap |
| SQL constructs  | 13    | CONNECT BY, (+) outer joins, ROWNUM, MERGE, SYS_CONTEXT, the MODEL clause, PIVOT, flashback queries |
| Packages        | 2     | package-level state, initialization blocks |
| System packages | 5     | UTL_FILE, UTL_HTTP/SMTP/TCP, DBMS_SQL, DBMS_LOB, DBMS_OUTPUT |
| Schema objects  | 14    | database links and remote calls over them, scheduler jobs, materialized view logs, queues, evolved types, unparseable DDL |
| Performance     | 5     | optimizer hints, global indexes on partitioned tables, plan baselines, query-rewrite MVs |

Stored PL/SQL is parsed with a full grammar, and code findings come
from the syntax tree and token stream, never from comments or string
literals. A unit the parser rejects keeps token-level coverage and is
itself reported. The parse also records every call site into a
queryable call graph, which is what the supplied-package rules read:
UTL_FILE in a comment is not usage, UTL_FILE.FOPEN(...) is.

Findings carry the rule id, severity (info to blocker), the object, and
what was seen. Every rule also defines remedy guidance and the
PostgreSQL extension that helps (orafce, pgtt, and so on):
`pgrecon report --remedies` appends it for each fired rule, `pgrecon
explain R-PKG-01` prints one rule's writeup (bare `pgrecon explain`
lists the catalog), and the JSON payload carries the same metadata in
a rules map for integrations.

## Estimating effort

    uv run pgrecon estimate --db sample.db

    Migration effort estimate (person-days)

      baseline and environment       5.0
      schema conversion              1.7
      finding remediation           74.3
      PL/SQL porting by volume       0.8
      data movement                  0.0
      development subtotal          81.7

    With testing and stabilization:
      low 106, expected 131, high 180 person-days (5.1 to 8.6 person-months)

The estimate is a sum of named components, so it can be argued with
line by line, and it is a range, because a point estimate for a
migration is a lie. Repeated findings of one rule cost a
severity-dependent fraction of the first fix, testing and
stabilization is applied on top at the share field reports actually
describe, and every run prints its assumptions. The rates are a
deliberately conservative default calibration; treat the output as a
scoping instrument, not a quote.

## The assessment report

    pip install "pgrecon[report]"
    pgrecon assessment --db sample.db --client "Example Ltd"

`pgrecon report` lists findings for the person doing the work;
`pgrecon assessment` writes the same facts as a document for the
person deciding about it: a grade, the estate, the migration hot
spots, the license exposure the dump shows, the findings with their
remedies, and the effort range. The complete findings list goes to a
CSV beside the HTML file.

- `--pdf report.pdf` prints it through headless Chromium. That needs
  the extra `pgrecon[pdf]` and one `playwright install chromium`.
- `--profile enterprise` prices the same components with slower rates
  and a larger share for testing, for a regulated organization;
  `--profile nimble` does the opposite for a small, automated one. The
  report names the profile and its rates. These are starting points,
  not measurements.
- `--prepared-by "Your Company" --website example.com` puts your name
  on the cover and in the footer. The default is Tech Style, where the
  report was written.
- `--ai` lets a language model write the prose sections. It is off by
  default, needs the extra `pgrecon[ai]` and an API key in
  `ANTHROPIC_API_KEY`, and sends counts, rule titles, the grade, and
  the effort range to the API. Object names and the client name are
  left out unless `--no-redact-names` is given. No number in the
  report comes from the model. It asks `claude-opus-5-6`; `--model` or
  the variable `PGRECON_MODEL` names another one, which an account
  with zero data retention needs, because that model keeps requests
  for 30 days.

Everything but `--ai` runs offline. The extras are optional: a plain
`pip install pgrecon` still brings three dependencies.

## Converting

    uv run pgrecon convert --db sample.db

The converter writes two files from the same inventory, offline like
everything else. The first is PostgreSQL DDL for what it can prove:
tables under a documented type mapping (NUMBER stays exact, never a
float), keys, checks, foreign keys, secondary indexes, native
partition children for range, list, hash, and composite layouts,
views transpiled with (+) joins folded to ANSI, sequences restarted
at their extracted position, synonyms as views, database links
scaffolded as oracle_fdw servers, generated columns, and standalone
functions and procedures whose every construct has a provably
equivalent PL/pgSQL form - comments and formatting carried through,
SELECT INTO made STRICT so NO_DATA_FOUND still raises, function
bodies left to PostgreSQL's own validation rather than disabling it.

Inside those routines the top-N idiom converts - a ROWNUM bound over
a sorted subquery becomes LIMIT - and MERGE carries over with its
action conditions moved onto the WHEN clauses, the SET aliases
dropped, and USING dual made a one-row source.

The second file is the residue: one line per declined object, naming
the construct and the line number. Packages, CONNECT BY, autonomous
transactions, REF CURSOR interfaces, BULK COLLECT, ROWNUM beside an
ORDER BY - the work that needs a person is refused by name, never
guessed at, and a routine that calls a refused routine is refused
with it.

Packages have a command of their own:

    uv run pgrecon flatten --db sample.db

It turns each package into a PostgreSQL schema of the same name.
Members go through the same rewriter as standalone routines; package
variables become typed session settings behind generated getters and
setters, set up by the package's own initialization block on first
use. It writes `packages.sql` and `packages_residue.txt`, and a member
it cannot prove is refused by name along with the members calling it.
Overloads stay overloads; one that PostgreSQL could not tell from
another is refused, and so are a second package of the same name and a
member named like a generated routine (`get_x`, `set_x`, `init`).
Apply `packages.sql` after the converted schema. One difference stays
and is noted in the residue: a session setting rolls back with its
transaction, an Oracle package variable does not.

For what stays in the residue, a language model can write a first
draft:

    pip install "pgrecon[draft]"
    pgrecon draft --db sample.db --max-items 5

This command sends the Oracle source of the chosen objects to the
model's API and needs a key in `ANTHROPIC_API_KEY`. PostgreSQL's own
parser reads each draft and never runs it. A draft marked `parsed` is
well formed, nothing more: tables, columns, functions, and types are
not looked up, SQL built as text is not read, and nobody has compared
it with the Oracle source. One the parser could not read whole is
marked `unchecked` and gets no `.sql` file. Drafts stay in their own
directory until a person has reviewed them. `--model` and
`PGRECON_MODEL` work here as they do for the assessment.

Two rules hold for `convert`. Nothing invalid ships: CI applies the
bundled sample's conversion to live PostgreSQL 16, 17, and 18 on
every commit (the live-apply job in ci.yml), and development applies every change
the same way, check_function_bodies on, before it lands. Nothing is
lost silently: whatever the converter cannot carry faithfully becomes
a named residue line instead of quietly wrong output.

## Status

Alpha. The extraction scripts and inventory are stable; the rule
catalog is growing. Effort points in the report are relative weights
for sorting findings; person-day ranges come from pgrecon estimate
and its visible calibration. The converter has shipped since 0.2 and
now covers schema structure, views, materialized views, triggers,
grants, and comments end to end on the test estates; the code lane
deliberately converts only what it can prove.

Scale is measured, not hoped for: a synthetic estate of 5,000 tables
and 100,000 lines of PL/SQL across 1,600 stored units, one of them a
16,000-line package body, loads and deep-parses in under 40 seconds
on a laptop, and reporting runs in about two. The generator lives at
tools/make_scale_dump.py, so the measurement is reproducible.

## Development

    uv sync
    uv run pytest
    uv run ruff check .
    uv run mypy src

See [CONTRIBUTING.md](CONTRIBUTING.md) for the commit conventions and
how to add a rule. Every rule lands with its fixture test.

The converter's laws are fuzzed as well. tools/fuzz_dump.py generates
an adversarial extraction dump from a seed - names past 63 bytes in
ASCII and Hangul, names that collide once Oracle's namespaces fold
into pg_class, reserved words as columns, every partition layout,
spools carrying an Oracle error or a foreign code page - and
tools/fuzz_run.py drives seeds through load, report, and convert,
checking that nothing crashed, that every object the loader stored is
either created in the DDL or named in the residue, and, given a
PostgreSQL, that the DDL applies. CI runs a fresh window of seeds
nightly against PostgreSQL 16 and 18 (fuzz.yml); locally:

    uv run python tools/fuzz_run.py --seeds 10

## Paritas tools and commercial support

pgrecon is one of the [Paritas tools](https://paritas.tech/tools/).
The whole tool is open under Apache-2.0, the assessment report and the
package flattener included. Commercial assessment and delivery, with
people who do the work, is available through
[Tech Style](https://tech-style.co). See [SUPPORT.md](SUPPORT.md) for the full support and
partner directory.

## Acknowledgements

pgrecon stands on excellent open source: the PL/SQL grammar from
[grammars-v4](https://github.com/antlr/grammars-v4) by Alexandre
Porcelli, Ivan Kochurkin, and Mark Adams, turned into a parser by
[ANTLR](https://www.antlr.org); Oracle-dialect SQL parsing by
[sqlglot](https://github.com/tobymao/sqlglot); the CLI by
[Typer](https://typer.tiangolo.com); the parser behind the optional
draft command by [postgast](https://github.com/eddieland/postgast) and
[libpg_query](https://github.com/pganalyze/libpg_query); and test
infrastructure on Gerald Venzl's
[Oracle XE container images](https://github.com/gvenzl/oci-oracle-xe).
Attributions are in [NOTICE](NOTICE).

## License

Apache-2.0. See [LICENSE](LICENSE).
