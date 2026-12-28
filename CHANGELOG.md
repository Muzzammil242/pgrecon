# Changelog

Release notes are written by hand, grouped by area. Dates use YYYY-MM-DD.

## Unreleased

- New command pgrecon assessment: one inventory as a graded HTML
  report, or a PDF with --pdf, with the findings in a CSV beside it.
  It has three calibration profiles for the effort range and a section
  on license exposure: the edition, the processors, and the separately
  licensed options the dump shows in use. The name on the cover and in
  the footer is a setting (--prepared-by, --website).
- New command pgrecon flatten: Oracle packages as PostgreSQL schemas,
  with package state in typed session settings and a named refusal for
  every member that cannot be proven. Overloads are kept, and a name
  that would replace another one in the schema is refused. convert
  declines packages as before.
- pgrecon assessment --ai lets a language model write the prose
  sections. It is off by default, sends no object names and no client
  name unless asked to, and supplies no number. --model or the
  variable PGRECON_MODEL names the model, here and in draft.
- New command pgrecon draft: a language model drafts rewrites for
  residue items, for a person to review. It sends those objects'
  Oracle source to the API. PostgreSQL's own parser reads every draft
  without running it. A draft marked parsed is well formed, nothing
  more; one the parser could not read whole is marked unchecked and
  gets no .sql file. The parser comes from postgast, which is BSD
  licensed.
- These commands were written by Muzzammil Sarwar in a separate
  repository and are now part of pgrecon under Apache-2.0.
- Their libraries are optional extras - report, pdf, ai, and draft - and
  a command says which one it is missing. The plain install keeps its
  three dependencies.
- convert has a second kind of target, PRE-RELEASE: --target paritas
  writes for Paritas, an Oracle-compatible distribution of PostgreSQL
  18. Its output may change, and it has not been checked against Oracle
  Database 21c. --server-version takes what select version() returns
  and refuses the wrong target. The script is for the Oracle port of a
  server in Oracle mode; on any other server it stops with an error
  before it creates anything. PostgreSQL stays the default, and what is
  written for it does not change.
- For Paritas, columns keep their Oracle types, NVARCHAR2 and NCHAR
  included. Packages, object types and autonomous triggers are written
  as the Oracle source holds them, and so is a routine that calls a
  supplied package the server has, lets NO_DATA_FOUND out of a
  function, or ends a transaction beside an exception handler.
- For Paritas, a table partitioned by interval keeps its INTERVAL
  clause, so the server makes the next partition itself, and hash
  partitions keep Oracle's form. The residue names each table where
  that is not possible. docs/paritas-target.md has the measurements
  and what is still open.

## 0.7.4 - 2026-12-14

- Oracle INTERVAL columns and PL/SQL declarations now convert with
  their fields: INTERVAL YEAR(n) TO MONTH becomes interval year to
  month, and INTERVAL DAY(n) TO SECOND(f) becomes interval day to
  second(f), where both used to become a bare interval. The column
  keeps Oracle's fractional-second precision (a bare interval kept
  six digits), the schema says which kind of interval it holds, and
  targets that refuse a bare INTERVAL as Oracle does accept it.
  PL/SQL declarations without precisions (INTERVAL DAY TO SECOND)
  convert too. PostgreSQL does not restrict values the way Oracle
  does, and the note on each column now says so: a YEAR TO MONTH
  column drops days and time silently instead of refusing them, a
  DAY TO SECOND column keeps years and months, and neither enforces
  the leading precision. Data read from Oracle never holds those
  fields, so a migration loses nothing.
- pgrecon is one of the Paritas tools (https://paritas.tech/tools/),
  which is now the project homepage. Commercial assessment and
  migration work goes through Tech Style (https://tech-style.co);
  README and SUPPORT.md say so.

## 0.7.3 - 2026-10-05

- PostgreSQL rejects a generated column in any partition key, and the
  subpartition key is the partition key of every first-level child.
  The guard that declines a table partitioned by a virtual column read
  the first-level key only; a composite layout with a virtual column
  as its subpartition key emitted PARTITION BY LIST over a GENERATED
  column, and PostgreSQL refused it. The nightly schema fuzz found the
  shape on 2026-10-03. The guard now covers both levels, with the same
  outcome: the table is emitted unpartitioned and the residue names
  the key, the level, and the rewrite to do by hand.

## 0.7.2 - 2026-09-24

- PostgreSQL has no ordering or equality operator for xml or json. A
  view or materialized view that sorts, groups, deduplicates,
  partitions a window by, or compares such a column now declines by
  name instead of shipping a statement PostgreSQL rejects. The nightly
  schema fuzz found the shape on 2026-09-24: a ROWNUM top-N view over
  a subquery ordered by an XMLTYPE column. Oracle refuses to sort
  XMLType too (ORA-22950), so only a view that never compiled carries
  it.
- Materialized views now run the same type-aware guards as plain
  views, the 0.7.1 day-arithmetic guard included; before, they ran
  neither.

## 0.7.1 - 2026-09-15

- The benchmark row is measured in CI. A manual workflow installs the
  eight public benchmark schemas - Oracle's HR, OE and CO, utPLSQL,
  PLJSON, Logger, Alexandria, and RECON_TEST - into a live Oracle XE
  21c, extracts them with the packaged script, converts, applies to
  PostgreSQL 16 with ON_ERROR_STOP off, and reports rejected
  statements and coverage per schema, counted the way the fuzzer
  counts: every answerable object is created, refused by name, or
  lost.
- Its first run found two Logger views PostgreSQL rejected. Oracle
  date arithmetic with a number counts days, and SYSTIMESTAMP - 5/1440
  has no operator on PostgreSQL. The fold now writes n * INTERVAL
  '1 day' where the date side is a pseudo-column or a date builder,
  and declines by name a date column plus a number, or a date minus a
  number column, wherever the column families are known: checks,
  defaults, index expressions, and single-source views. The re-run:
  423 statements over 594 answerable objects, zero rejected, none
  lost.

## 0.7.0 - 2026-09-03

- The full Oracle loop runs in CI, nightly and on any change to the
  extraction path: Oracle XE 11g (legacy script), XE 21c, and Oracle
  Free 23ai start inside the job, take the synthetic estate, run the
  packaged extraction script, and hand the dump to load, convert, and
  a live PostgreSQL apply. Two guards fail the run on a spool that
  carries a server error or a load that had to degrade rows. 23ai is
  verified for the first time; the legacy tier is verified on every
  run instead of once per lab session.
- The live-apply job proves the bundled sample on PostgreSQL 16, 17,
  and 18 on every commit, with check_function_bodies set explicitly.
- Every rule has a fixture test; fifteen that were exercised nowhere
  gained minimal inventories. The bundled sample's headline numbers
  are asserted so they cannot drift between releases.
- Three rules take the catalog to 79: spatial columns (SDO_GEOMETRY
  and the Oracle Spatial family, mapped toward PostGIS), session
  context reads (SYS_CONTEXT and USERENV, detected as calls at the
  token level so a column named sys_context stays silent), and
  remote calls over a database link (a callee with @link, which
  postgres_fdw cannot serve).
- A schema fuzzer guards the converter's laws: tools/fuzz_dump.py
  generates adversarial extraction dumps from a seed and
  tools/fuzz_run.py checks every seed for crashes, for objects that
  left the inventory without reaching the DDL or the residue, and,
  given a PostgreSQL, for rejected statements. A nightly job runs a
  fresh window of seeds against PostgreSQL 16 and 18.
- The fuzzer's first findings, fixed: a check constraint whose
  condition never reached the inventory, a view whose DDL never
  reached the dump, and a routine without source are now declined by
  name instead of vanishing; the loader's DDL marker accepts names
  with spaces; materialized views with case-sensitive names convert
  under their catalog spelling.
- One identifier convention across every emitter: a name Oracle
  stored in uppercase folds to lowercase, a name created quoted with
  lowercase letters keeps its case, and reserved words are quoted
  lowercase - so a table, its checks, comments, grants, triggers, and
  the views over it all spell it the same way. Trigger names and
  their tables are quoted when they need it.
- From the live-apply law's first run, six more shapes that used to
  ship as DDL PostgreSQL rejects now convert or decline by name: a
  column default drawn from a sequence in the catalog's own spelling
  becomes nextval over the converted sequence; EMPTY_CLOB and
  EMPTY_BLOB defaults become empty values; a sequence whose last
  value lies outside its bounds is declined instead of emitted with
  an impossible START; partitioning by a virtual or unconverted
  column is declined and the table emitted plain; TRUNC and ROUND
  over a date column or date expression decline in defaults, index
  expressions, and check conditions; an index expression that parses
  as an alias declines instead of shipping as nonsense.
- Foreign keys whose columns map to types PostgreSQL cannot compare
  through the key (NUMBER against NUMBER(10) lands as numeric against
  bigint, VARCHAR2 against CHAR as text against char), or whose column
  count differs from the referenced key, decline by name. USER in an
  expression becomes current_user; a default that refers to a column
  or an untranslated pseudo-column, or a string literal longer than
  its column, declines instead of shipping DDL PostgreSQL rejects.
- Indexes and check conditions over a column the converted table does
  not have decline by name, as do foreign keys whose referenced key
  was itself declined, virtual columns that read another virtual
  column, and materialized views whose container repeats a column
  name; a multi-column range partition now bounds every key column
  in its floors and its open upper bound.
- Expressions that lean on Oracle's implicit conversions decline where
  the column types are known: UPPER over a NUMBER, NVL of a VARCHAR2
  with 0, and their kin in defaults, virtual columns, index
  expressions, and check conditions. HEXTORAW and RAWTOHEX become
  decode and encode. Indexes and keys over XMLTYPE or JSON columns
  decline, since the mapped types have no btree operator class, and a
  unique index on a partitioned table declines unless it carries
  every partition key column.
- The top-N idiom converts: a ROWNUM bound that is a plain conjunct
  of a query's WHERE becomes LIMIT on that query, in views and
  materialized views; ROWNUM beside ORDER BY in the same query,
  projected, or compared with a column declines by name. Cursor FOR
  loops in converted routines get their loop variable declared as a
  record, which PL/pgSQL requires and Oracle did by itself. TRUNC and
  ROUND over a text column decline; an index expression naming a
  column the table does not have declines; a grant option to PUBLIC
  is dropped with a note, since PostgreSQL grants options to roles.
- Unique keys and unique indexes on a composite-partitioned table must
  carry the subpartition key as well, since PostgreSQL's children are
  partitioned tables themselves; a view over one table that names a
  column the converted table does not have declines instead of
  shipping a query PostgreSQL rejects.
- The code lane converts two more Oracle idioms instead of refusing
  them. A ROWNUM bound that is a plain conjunct of a SELECT's WHERE
  becomes LIMIT on that query - the SELECT ... WHERE ... AND ROWNUM = 1
  lookup and the sorted-subquery top-N; ROWNUM beside ORDER BY, GROUP
  BY, DISTINCT, an aggregate, or a set operation in the same query,
  under OR, or in DELETE and UPDATE, declines with the reason. MERGE
  statements carry over: an action's trailing WHERE moves onto its WHEN
  clause as AND (...), SET t.col loses the alias PostgreSQL rejects,
  and USING dual becomes a one-row source; WHEN MATCHED ... DELETE
  declines by name.
- String length semantics. Both extraction scripts now capture
  CHAR_LENGTH and CHAR_USED for every column, and string widths map by
  characters - what PostgreSQL counts - so VARCHAR2(30 CHAR) becomes
  varchar(30) instead of varchar(120), and NVARCHAR2(200) varchar(200)
  instead of varchar(400). R-TYPE-09 (info) reports columns declared
  in BYTE semantics in a multibyte database, where the converted
  columns accept more text than Oracle did, and the converter leaves a
  note per affected table; the catalog is at 80 rules.
- The environment rules (character set, grants) live in their own
  module; a table refused for a column clash no longer leaves a stray
  truncation note behind; dependencies refreshed (sqlglot 30.17, ruff
  0.16.5, mypy 2.3.1) with the hook pin moved alongside.
- The bundled example dump is regenerated from the Oracle-loop job:
  35 spool files including grants, comments, character set, license
  posture, feature usage, partition bounds, sequences, and column
  defaults. Expected result moves to 57 findings and 77.2 points.

## 0.6.0 - 2026-08-27

- Privileges and documentation travel with the schema. The extraction
  captures object grants, table and column comments, and the database
  character set in both script tiers; the converter emits COMMENT ON
  for every surviving object and GRANT statements with their roles
  bootstrapped idempotently - Oracle READ maps to SELECT, sequence
  privileges map to USAGE and UPDATE, and anything without a direct
  counterpart is a named residue line, EXECUTE included, because
  PostgreSQL grants on routines need an argument list. Two rules
  join the catalog at 76: the character-set encoding decision and a
  per-grantee inventory of grants to migrate.
- The runbook writes apply_schema.sh: the converted structure, the
  flattened packages, and the reviewed drafts applied in order with
  an error log - the script this project kept writing by hand on the
  lab bench, finally an artifact the client's DBA runs.
- Every emitted name passes through one namespace map that mirrors
  the target's. PostgreSQL keeps tables, views, materialized views,
  sequences, indexes, and key-backing indexes in a single namespace
  per schema and truncates identifiers to 63 bytes; Oracle partitions
  its namespaces differently and allows 128-byte names from 12.2, so
  a legal source schema can hold pairs that fold to one name. The
  first claimant wins; a later collider becomes a residue line naming
  the earlier object - including the cases where CREATE OR REPLACE
  would otherwise replace it silently. Colliding columns refuse their
  table with both names in the reason, indexes and key constraints
  that merely share a table's name keep their suffixed rename, a long
  name that stays unique emits with a truncation note, and routines,
  per-table constraints, and triggers get the same treatment under
  their own namespaces.
- A malformed spool row degrades instead of crashing the load: the
  good rows land, a load_warning meta row counts the skipped ones,
  and a client's dump never aborts an ingestion. Found when a live
  extraction spooled a server error message into grants.csv; the
  query is fixed and the loader now survives the class.

## 0.5.0 - 2026-08-23

- Materialized views convert for real when the dump carries their
  defining query: CREATE MATERIALIZED VIEW with the container's
  column names, the query through the same translation and guards as
  views, and notes for the refresh method and query rewrite.
  Constraints, foreign keys, and triggers that target a materialized
  view refuse by name - PostgreSQL does not allow them there.
  Query-less dumps keep the container-table behavior.
- Ten rules from the field close the gap catalog at 74: MODEL,
  PIVOT/UNPIVOT, flashback queries, multi-table INSERT, WITH
  FUNCTION, SQL macros, invisible columns, read-only tables,
  DEFAULT ON NULL, and materialized view logs. The SQL constructs
  detect at the token level, so a PIVOT in a comment stays silent.
- pgrecon runbook generates the data-movement artifacts: a data-only
  ora2pg configuration, row-count and spot-sum validation SQL for
  both engines, post-load sequence alignment, materialized view
  refresh and ANALYZE steps, and the cutover checklist. The tool
  still never connects to a database; it directs the move instead.
- The extraction scripts capture license posture and the two facts
  that were LONG-locked. license.csv carries the edition banner and
  cpu counts; feature_usage.csv carries DBA_FEATURE_USAGE_STATISTICS
  (both need SELECT_CATALOG_ROLE and degrade to empty files without
  it). Materialized views now arrive with their defining query, and
  partitions with their full HIGH_VALUE - complete in the modern
  script via SET LONG, and in the legacy script through the same
  PL/SQL streaming the view DDL already used, where HIGH_VALUE keeps
  the 180-byte cut with its truncated flag. The inventory gains
  license_facts and feature_usage tables and a query column on
  mviews.

## 0.4.0 - 2026-08-21

- CONNECT BY views convert to WITH RECURSIVE: one table, one PRIOR
  equality, projections of plain columns, LEVEL, and
  SYS_CONNECT_BY_PATH with a literal separator. START WITH filters
  the base branch, a WHERE applies after the hierarchy as Oracle
  evaluates it, and a hidden key column carries the parent join so
  the projection list does not have to. NOCYCLE, ORDER SIBLINGS BY,
  joins, and PRIOR expressions refuse by name. Verified row-for-row
  against a live Oracle database running the original view.
- DECODE translates with Oracle's null rules intact: an empty-string
  argument is a NULL search, result, or default, so it becomes IS
  NULL or a NULL literal instead of a comparison against '' that
  could never match. Literal searches keep plain equality; a column
  search carries the both-NULL match DECODE gives it.
- Views over JSON_TABLE refuse by name instead of surfacing a parser
  error: PostgreSQL adds JSON_TABLE in version 17 with different
  clause syntax, and the residue line now says so.
- Materialized views stop converting silently: DBMS_METADATA hands
  them over as container tables, so the table still converts and a
  residue line now names the loss - the defining query is not in the
  inventory, refresh must be scheduled by hand, and query rewrite has
  no PostgreSQL counterpart.

## 0.3.0 - 2026-08-20

- Triggers convert: a simple DML trigger becomes a trigger function
  plus the CREATE TRIGGER statement PostgreSQL wants. :NEW and :OLD
  lose their colons, INSERTING/UPDATING/DELETING become TG_OP tests,
  bare RETURN gains the row result, UPDATE OF column lists survive
  from the parse tree, WHEN clauses translate through the same
  folding as views, and disabled triggers stay disabled via ALTER
  TABLE. Compound triggers, INSTEAD OF, system triggers, and
  UPDATING('column') refuse by name; sequence-fed triggers convert
  and carry a note pointing at generated identity columns.
- Concatenation carries Oracle's NULL semantics: every || chain
  becomes NULLIF(concat(...), ''), in PL/SQL bodies and trigger
  functions through the mechanical rewriter and in views, check
  conditions, defaults, and trigger WHEN clauses through the
  expression folding. Oracle treats NULL as the empty string where
  PostgreSQL || yields NULL; concat() ignores NULLs, and NULLIF
  restores the one case Oracle does return NULL - every part empty.
  Inner rewrites (SYSDATE, NVL, bind folding) compose inside the
  operands, and Oracle's CONCAT() function folds the same way.
- Five emission guards from a nine-schema live sweep: Oracle identity
  columns (ISEQ$$ defaults) become integer identity columns instead of
  leaking their internal sequence reference; SYSTIMESTAMP folds to
  CURRENT_TIMESTAMP in expressions; SYS_OP_* internal functions refuse
  in defaults and index expressions; Oracle's I_SNAP$ materialized
  view support indexes are skipped with a note; object views refuse by
  name. Database links now ship as a commented oracle_fdw recipe
  rather than live DDL, keeping every emitted statement applicable on
  a vanilla server. Divisions in folded expressions cast their
  numerator to decimal - Oracle NUMBER arithmetic is exact decimal,
  where the generator's double precision broke two-argument ROUND.

## 0.2.1 - 2026-08-19

- Bare procedure-call statements become CALL statements with the
  parentheses CALL requires, resolved against the extracted
  procedures.
- Two more provable code rewrites: EXIT WHEN cursor%NOTFOUND directly
  after a FETCH of the same cursor becomes EXIT WHEN NOT FOUND, which
  is what plpgsql's FOUND reports at that point; and :name bind
  placeholders inside EXECUTE IMMEDIATE literals fold to numbered
  parameters when their count matches the USING arity, because Oracle
  binds them by position exactly as PostgreSQL numbers them. OUT bind
  arguments refuse; mismatched counts stay verbatim under the
  existing verify-by-hand note.
- Sized character declarations in code (VARCHAR2(200) and friends)
  now map; the size pattern never matched type names containing a
  digit, so they were refused as unsupported.

## 0.2.0 - 2026-08-19

- The converter grows a code lane: standalone functions and
  procedures whose every construct is provably equivalent convert
  mechanically to PL/pgSQL - headers, parameter modes and defaults,
  a documented type mapping for declarations, cursor declarations,
  cursor%ROWTYPE as record variables, NVL to COALESCE, SYSDATE to
  CURRENT_TIMESTAMP, sequence NEXTVAL to nextval validated against
  extracted sequences, DBMS_OUTPUT.PUT_LINE to RAISE NOTICE,
  EXECUTE IMMEDIATE to EXECUTE, q-quoted literals, FROM DUAL
  removal, and exception conditions mapped only where behavior
  matches (DUP_VAL_ON_INDEX, ZERO_DIVIDE). Comments and formatting
  survive, because edits splice the original source. Everything
  semantic refuses by name and line into the residue report -
  autonomous transactions, REF CURSOR, BULK COLLECT and FORALL,
  collections, CONNECT BY, ROWNUM, DECODE, cursor attributes,
  unproven calls and anchors - and a unit that calls a refused unit
  refuses with it. Function bodies validate on the target with
  check_function_bodies on, never disabled.
- Expression guards walk the re-parsed syntax tree instead of
  matching text, so a string literal that merely mentions SYS_GUID
  stays innocent while real calls still decline, and TO_DATE guards
  inspect the actual first argument.
- The converter covers the rest of schema structure: sequences
  restarted at their extracted position with bigint-safe bounds,
  schema-local synonyms as updatable views, database links
  scaffolded as oracle_fdw servers awaiting credentials, column
  defaults translated through the same folding as views (SYSDATE
  becomes CURRENT_TIMESTAMP), and virtual columns as PostgreSQL
  generated columns. Defaults with no PostgreSQL counterpart, such
  as SYS_GUID, decline by name instead of failing on the target.
- pgrecon convert begins: schema structure to PostgreSQL DDL, offline
  from the inventory's dictionary facts. Tables with a documented
  type mapping, primary and unique keys, checks, and foreign keys;
  everything the converter cannot port faithfully lands in a residue
  report naming the object and the reason instead of becoming wrong
  DDL. Global temporary tables are residue with a pointer to pgtt.
- Partition bounds are extracted (HIGH_VALUE through the same chunked
  path as check conditions, subpartitions and subpartition keys
  included) and converted to native partition children: RANGE with
  correct LESS-THAN to FROM/TO translation and MAXVALUE, LIST with
  DEFAULT partitions, HASH with MODULUS/REMAINDER, and composite
  shapes. A bound the converter cannot translate faithfully omits
  that table's whole child set with a named reason; interval-driven
  creation carries a note pointing at scheduled creation such as
  pg_partman.

## 0.1.5 - 2026-08-18

- Conditional compilation is handled and flagged (R-SRC-21): $IF
  directives are blanked before parsing so every branch's code stays
  analyzed, inquiry references such as $$plsql_unit parse as
  expressions, and the directive itself becomes a finding, because
  the port has to pick a branch. 64 rules.
- Object-type methods with DEFAULT parameter values and type
  declarations carrying OID identity clauses no longer count as
  parse failures; both are legal Oracle the vendored grammar
  predates. Found by feeding pljson, Logger, utPLSQL, and the legacy
  Oracle sample schemas through the tool.

## 0.1.4 - 2026-08-18

Fixes from an independent code review; thanks to its author.

- Indexes whose GENERATED flag arrives NULL from a partial dump no
  longer silently escape the function-based and global-index rules.
- The effort baseline no longer scales per table: environments and
  cutover scaffolding do not grow linearly with table count, and at
  estate scale the old rate produced an indefensible number. The
  baseline is flat; per-object work stays in schema conversion where
  it belongs.
- The effort rates are described as what they are: the author's
  field defaults, uncited and visible, to be calibrated per
  engagement.
- The import boundary check now also covers the commercial report
  package, so deterministic code cannot grow a dependency on it.
- orafce is credited on the rules it genuinely helps: UTL_FILE,
  DBMS_OUTPUT, and DECODE.
- A hand-mangled numeric field in a dump degrades to a missing value
  instead of aborting the load, and pgrecon load says out loud that
  it replaces an existing database file.
- The SQL% fallback grep no longer matches PLSQL%.

## 0.1.3 - 2026-08-15

- Wrapped PL/SQL gets its own rule (R-SRC-20): a wrapped unit is
  obfuscated bytecode with nothing to assess from the database, so it
  is reported as needing its original source instead of producing a
  parse failure and garbage token matches. 63 rules.
- Assessment scale is measured: a synthetic estate of 5,000 tables
  and 100,000 lines of PL/SQL across 1,600 stored units, including a
  16,000-line package body, loads and deep-parses in under two
  minutes and reports in seconds. tools/make_scale_dump.py generates
  the estate, so the measurement is reproducible.

## 0.1.2 - 2026-08-15

- Table DDL as DBMS_METADATA emits it in the field now parses:
  spelled-out partition specification lists, DEFERRABLE constraint
  states, INTERVAL column types with spaced precision, LONG RAW, and
  virtual column visibility markers no longer count as parse
  failures. Found by assessing real extracted corpora, including
  Oracle's official sample schemas.
- Evolved object types are handled and flagged: DBA_SOURCE lists the
  CREATE and the ALTER TYPE statements that changed it in one
  listing, which used to defeat the parse. The original definition
  now parses alone and the evolution is a finding of its own
  (R-OBJ-09), because in-place type evolution has no PostgreSQL
  equivalent. 62 rules.
- XDB's machine-generated helper triggers (PURCHASEORDER$xd and
  friends) are recorded as generated instead of parse failures; they
  are Oracle's machinery, not user code to port.

## 0.1.1 - 2026-08-14

Packaging and attribution; no behavior changes.

- The unused PostgreSQL-syntax validation helper and its pglast
  dependency are removed from the core. pglast is GPL-3.0 licensed,
  which does not belong in the requirements of an Apache-2.0
  package; server-grade validation returns with the report layer,
  where it can live under its own terms.
- A NOTICE file attributes the vendored grammars-v4 PL/SQL parser,
  and the README acknowledges the projects pgrecon builds on.

## 0.1.0 - 2026-08-14

First public release: offline extraction, a queryable inventory, and a
61-rule assessment engine, verified end to end against real Oracle XE
11g and 21c instances.

Extraction

- Offline SQL*Plus script over dictionary views only; SELECT
  statements a DBA can review line by line. DDL via DBMS_METADATA,
  structured facts (constraints, indexes, partitioning, synonyms,
  triggers, database links) via dedicated spools. LONG-typed dictionary
  columns (check conditions, index expressions) read through PL/SQL
  chunkers.
- Legacy script variant for Oracle 9.2 through 11.1: hand-built CSV
  for old SQL*Plus clients, DDL reconstructed from the catalog instead
  of DBMS_METADATA, byte-safe line chunking for pre-10.2 DBMS_OUTPUT
  limits.
- Runtime guards stop a too-old client or server with a message
  pointing at the right variant instead of spooling a broken dump.
  pgrecon script --source-version picks the variant automatically.
- Performance posture is extracted: partitioned-index locality,
  per-object parallel degree, query-rewrite and refresh settings of
  materialized views, and SQL plan baselines and stored outlines
  (outlines only on the legacy tier).
- Scripts instruct the DBA to export NLS_LANG=.AL32UTF8 so dumps spool
  as UTF-8 regardless of the database character set.

Inventory

- SQLite database with seventeen fact tables covering objects, tables,
  columns, source, dependencies, features, DDL, constraints and their
  columns, check conditions, indexes with columns and expressions,
  partitioning, synonyms, triggers, and database links.
- Extracted DDL is parsed with sqlglot's Oracle dialect. The stored
  text stays verbatim; parsing runs on a normalized copy that strips
  DBMS_METADATA artifacts (constraint-state keywords, identity column
  options, the VIRTUAL marker). Parse failures and opaque fallback
  parses are recorded as data.
- Loads tolerate partial dumps and real SQL*Plus quirks such as the
  blank line that opens every spool.
- Dumps in any encoding load without crashing: undecodable bytes
  degrade to replacement characters and leave a warning row in the
  inventory, and pgrecon load --encoding recovers full fidelity when
  the code page is known. Verified with Korean, Chinese, Japanese,
  Hebrew, Arabic, Cyrillic, and German object names.

PL/SQL analysis

- Stored units are parsed at load time with a full PL/SQL grammar
  (grammars-v4 via ANTLR, vendored as generated code so installation
  never needs Java). Parsing tries fast SLL prediction first, retries
  in full LL only when that bails, and records the outcome per unit.
- A tree walk plus a token-channel scan store migration-relevant
  facts in the inventory: transaction control, dynamic SQL, GOTO,
  FORALL, collection types, autonomous transactions, swallowed
  exceptions, SYSDATE, DECODE, ROWNUM, pipelined functions, implicit
  cursor attributes, CONNECT BY, and (+) joins.
- Code rules read those facts first, so constructs sitting in
  comments or string literals stop producing findings. Units that
  fail to parse keep token-level coverage, and inventories loaded by
  older versions still report through the same fallback.
- Call sites land in a plsql_calls table (caller, callee, line): the
  supplied-package rules read it instead of matching text, and it is
  the raw material for dependency clustering in the report stage.

Rules

- 61 deterministic rules across data types, storage, PL/SQL code, SQL
  constructs, package structure, system package usage, schema
  objects, and performance. Every rule ships with fixture tests.
- ROWID, UROWID, and BFILE columns get type rules, and ROWID usage in
  code is read from the token stream: ctid is not a stable row
  address, and BFILE has no counterpart at all.
- The empty-string trap gets its own rule: Oracle treats '' as NULL
  and PostgreSQL does not, so every empty-string literal is a site
  where behavior changes silently. The lexer tells a real '' from the
  escaped quote in 'don''t', which text matching cannot.
- The performance category starts with optimizer hints: statements
  tuned by hand for Oracle's planner are marked for a fresh plan on
  PostgreSQL instead of a blind rewrite.
- Findings carry a stable rule id, severity, the object, and the
  evidence seen, including source line numbers for code findings.
- Parse failures surface as findings (R-DDL-01, R-DDL-02) so nothing
  drops out of the assessment silently.

CLI

- pgrecon script, load, report, and info. Reports print text or JSON;
  the JSON payload includes a severity summary and a provisional
  effort-point total.
- pgrecon -v logs progress and per-unit parse warnings to stderr;
  stdout stays clean for report output, and logs never carry PL/SQL
  body text.
- Remedies are part of the output: report --remedies appends each
  fired rule's guidance with its helping extension, pgrecon explain
  shows one rule's writeup or lists the catalog, and the JSON payload
  carries a rules map with title, severity, effort, remedy, and
  extension for every rule that fired.
- pgrecon estimate prices the migration in person-days from named
  components: baseline, schema conversion, finding remediation with
  severity-dependent repetition discounts, code volume, and data
  movement, with a testing-and-stabilization factor range on top.
  Every run prints its assumptions, and the JSON output carries the
  same breakdown.
- A bundled example dump (examples/dump_oracle21c, extracted from a
  real Oracle XE 21c instance) makes the whole pipeline runnable
  without an Oracle installation.
