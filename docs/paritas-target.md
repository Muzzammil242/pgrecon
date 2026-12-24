# Paritas as a migration target

Status: PRE-RELEASE. The Paritas target is not part of any pgrecon
release. It lives on a branch of its own, its output may change
without notice, and nothing it writes has been checked against Oracle
Database 21c yet (section 8). The PostgreSQL target is not affected.

This is the design note for the first slice. Section 9 lists what has
been measured on a Paritas server; section 8 lists what is still owed.

## 1. What Paritas is, for this tool

Paritas is an Oracle-compatible distribution of PostgreSQL 18. It speaks
the PostgreSQL wire protocol, so `psql`, `COPY` and the usual drivers
reach it, but in Oracle mode it takes Oracle column types as they are
declared: `VARCHAR2`, `NUMBER`, a `DATE` that keeps the time of day
(section 9, M3). The aim of a migration to Paritas is the opposite of a
migration to PostgreSQL: the Oracle application should change as
little as possible, so the DDL and the stored code should stay close to
the Oracle original instead of being rewritten to PostgreSQL forms.

pgrecon today has one target, PostgreSQL. This note says what a second
target changes at each stage, which conversions stop being needed,
which are still needed, and what can break.

## 2. How statements in this note are marked

A statement about what a Paritas server does is one of two kinds:

- measured - the statement was run against a Paritas server and the
  result was seen. Section 9 holds every measurement, numbered M1 to
  M9, and a statement elsewhere in the note names the number.
- `[not measured]` - it has not been run here. It is an assumption
  the design leans on, to be measured before anyone relies on it.

The behaviour of any construct on Paritas that this note does not
mention is not yet measured here either.

Statements about Oracle behaviour in this note come from pgrecon's
existing rules and code. No new expected Oracle value is introduced
here. Where a decision needs one, it is listed in section 8 for a run
against Oracle Database 21c.

## 3. Shape of the change in pgrecon

pgrecon never connects to a database. `convert` reads the SQLite
inventory and writes a script; a person applies it with `psql`. That
stays true for a Paritas target.

- A target kind, `postgres` (the default) or `paritas`, is chosen with
  `pgrecon convert --target`. With `postgres`, output is byte for byte
  what it is today.
- The target kind is passed down to the emitters that differ. Emitters
  that do not differ are not touched.
- "Detection on connect" cannot be literal, because there is no
  connection. It is done in two places instead:
  1. A pure function classifies a server from the text of
     `select version()`. `pgrecon convert --server-version "<text>"`
     uses it: given alone it picks the target, given with `--target` it
     refuses a mismatch before anything is written.
  2. A script written for Paritas opens with a guard that `psql` runs
     at apply time. It stops the apply when the server is not Paritas,
     before the first `CREATE`.

## 4. Stage by stage

### 4.1 Connection and identification

- The version text is `PostgreSQL 18.x (Paritas Postgres Enterprise
  Server 1.0.0) on <host>, compiled by ...`; the substring `Paritas
  Postgres Enterprise Server` identifies the product (M1).
- `SHOW paritas.compatible_mode` gives `oracle` in an Oracle cluster
  (M1).
- Both ports of the measured cluster (`port` and `paritas.port`)
  reported Oracle mode (M1). A script is therefore not made safe by
  the port it is applied through; the guard looks at the product, not
  at the port.
- The guard uses `psql` meta commands (`\gset`, `\if`, `\quit`). The
  Paritas `psql` runs them (M2); that the guard stops the script on a
  stock PostgreSQL is `[not measured]`.

### 4.2 Assessment (rules, report, estimate)

Not changed in the first slice. The rules describe the distance from
Oracle to PostgreSQL. For a Paritas target some findings stop being
work (the column types of section 4.3, for one) and others may
appear. A target-aware rule catalog is a later step; until then a
report made for a Paritas migration overstates the effort and says
nothing about what Paritas itself refuses.

### 4.3 Conversion: column types (first slice)

For PostgreSQL the type map narrows and renames. For Paritas the Oracle
type is kept as declared:

| Oracle | PostgreSQL target (today) | Paritas target | On Paritas |
|---|---|---|---|
| NUMBER | numeric | NUMBER | accepted (M3) |
| NUMBER(p), NUMBER(p,0) | smallint, integer, bigint or numeric(p) | NUMBER(p) | accepted (M3) |
| NUMBER(p,s) | numeric(p,s) | NUMBER(p,s) | accepted (M3) |
| FLOAT(b) | double precision | FLOAT(b) | accepted (M3) |
| BINARY_FLOAT, BINARY_DOUBLE | real, double precision | unchanged | accepted (M3) |
| VARCHAR2(n BYTE or CHAR) | varchar(n) | VARCHAR2(n BYTE) or VARCHAR2(n CHAR) | accepted (M3) |
| CHAR(n BYTE or CHAR) | char(n) | CHAR(n BYTE) or CHAR(n CHAR) | accepted (M3) |
| NVARCHAR2(n) | varchar(n) | VARCHAR2(n CHAR), with a note | NVARCHAR2 refused (M4) |
| NCHAR(n) | char(n) | CHAR(n CHAR), with a note | NCHAR `[not measured]` |
| CLOB, NCLOB, BLOB | text, text, bytea | unchanged | accepted (M3) |
| RAW(n) | bytea | RAW(n) | accepted (M3) |
| LONG, LONG RAW | text, bytea | unchanged, with a note | accepted (M3); use in conditions `[not measured]` |
| DATE | timestamp(0), with a note | DATE, no note | accepted, keeps the time of day (M3) |
| TIMESTAMP(n) | timestamp(n), 6 at most | TIMESTAMP(n), 6 at most | (6) accepted (M3); above 6 `[not measured]` |
| TIMESTAMP(n) WITH TIME ZONE | timestamptz(n) | unchanged, with a note | accepted (M3); offset kept or not `[not measured]` |
| TIMESTAMP(n) WITH LOCAL TIME ZONE | timestamptz(n), with a note | unchanged | accepted (M3) |
| INTERVAL YEAR(n) TO MONTH | interval year to month | unchanged | accepted (M3) |
| INTERVAL DAY(n) TO SECOND(m) | interval day to second(m) | unchanged, m 6 at most | accepted (M3) |
| XMLTYPE | xml, with a note | XMLTYPE, with a note | accepted (M3); methods `[not measured]` |
| ROWID, UROWID, BFILE, SDO_GEOMETRY, user types | residue | residue | `[not measured]` |

"Accepted" is a `CREATE TABLE` that returned no error. The notes the
converter attaches to NCHAR, to LONG, to TIMESTAMP precision and
offsets, and to XMLTYPE are about behaviour that is `[not measured]`.
Each of them opens what it asks with "not yet checked on a Paritas
server": they are things to check, not findings. The note on
NVARCHAR2 states the refusal that was measured (M4).

Consequences:

- The length semantics are always written out, so the result does not
  depend on the server's `nls_length_semantics`, and the residue note
  about BYTE-sized columns accepting more text than Oracle is not
  needed for Paritas.
- The note "Oracle DATE carries a time of day" is not needed.
- A dump made by an older extraction script has no CHAR_USED fact. For
  such a column the width is written without a unit. The server read
  back a unitless VARCHAR2(50) the same as VARCHAR2(50 BYTE) with
  `nls_length_semantics` at `byte` (M1, M3).
- ROWID stays residue: a stored Oracle row address means nothing
  after the move.
- Internally the converter still computes the PostgreSQL type for every
  column. The guards that compare types (foreign key compatibility,
  index operator classes, expression families) keep using it. For a
  Paritas target they can decline a case the server would take. That
  is the safe direction: the item lands in the residue report.

### 4.4 Conversion: what stays as it is for PostgreSQL

Everything but the column types is written as for PostgreSQL in the
first slice. These forms were applied to the server:

| Oracle form | What is written | On Paritas |
|---|---|---|
| `DEFAULT seq.NEXTVAL` | `DEFAULT nextval('seq')` | accepted (M7) |
| Oracle partition clauses | `PARTITION BY` + `PARTITION OF` children; a date bound is a `TIMESTAMP` literal | accepted (M8, M9) |
| `CREATE SYNONYM` | a view over the target, or residue | view accepted (M9) |
| `CONNECT BY` in a view | `WITH RECURSIVE` | accepted (M9) |
| Materialized view with BUILD / REFRESH | PostgreSQL form | accepted (M9) |
| `EMPTY_CLOB()`, `EMPTY_BLOB()` defaults | dropped, see section 5, item 3 | M7 |
| Virtual column | `GENERATED ALWAYS AS (expr) STORED` | accepted (M7) |
| Database links | commented scaffold, residue | nothing is applied |
| Storage clauses, tablespaces | never emitted | nothing is applied |
| Identity column on bigint | unchanged | accepted (M6); on NUMBER `[not measured]` |

Whether Paritas would also take the Oracle form of each row is
`[not measured]`. Until it is, the PostgreSQL form is the one known to
apply.

### 4.5 Conversion: later slices

In the order they are worth doing, each only after measurement:

1. Stored code kept as Oracle source. For PostgreSQL every package and
   object type is residue and each function is rewritten to plpgsql
   behind a strict gate. For Paritas the unit text from ALL_SOURCE
   could be emitted as it is. This is the largest gain and the largest
   risk, because a unit that compiles can still behave differently.
   Which PL/SQL constructs the server takes is `[not measured]`.
2. Views, check conditions and column defaults kept as Oracle text
   instead of going through the PostgreSQL transpiler.
3. Quoted identifiers (section 5, item 1).
4. Sequences with their Oracle options, global temporary tables and
   grants: all `[not measured]`.

### 4.6 Data load

Not changed in the first slice; `runbook` still writes PostgreSQL
artifacts. A later `runbook --target paritas` needs these measured
first, and all are `[not measured]`: `COPY` into the kept types, how
date text in the data is read, whether an empty string in the data
arrives as NULL, and whether ora2pg can load into the Oracle types.

### 4.7 Validation

Not changed in the first slice. The Oracle-side row count script is
unchanged. The target-side script keeps using `pg_catalog`, which the
measurements in section 9 read without trouble. What "the schema
applied with no error" proves for stored code on Paritas is
`[not measured]`.

## 5. What can break

1. Quoted identifiers. pgrecon folds names to lower case and quotes a
   name only when it must (`"order"`). On the measured cluster,
   `identifier_case_switch` is `interchange` (M1) and a table created
   as `"order"` is stored as `ORDER` (M5). How the application's own
   `"ORDER"` is stored, and so whether the two meet, is
   `[not measured]`, as is the list of words that need quoting. Until
   then a Paritas script can carry a quoted name the application will
   not find. Unquoted names were created and found without trouble
   (M9). The first slice does not change identifier handling.
2. Expressions written for PostgreSQL. Views, check conditions and
   defaults still pass through the PostgreSQL transpiler. Rewrites that
   make up for PostgreSQL semantics (NULL-safe `||`, day arithmetic as
   intervals, `DECODE` as `CASE`) run on a server in Oracle mode. The
   example's views were accepted (M9); whether each rewritten form
   gives Oracle's answer is `[not measured]`.
3. `EMPTY_CLOB()` and `EMPTY_BLOB()` defaults become `''` for
   PostgreSQL. On Paritas a column with `DEFAULT ''` stores NULL (M7),
   not an empty LOB, so for a Paritas target such a default is dropped
   with a residue note instead.
4. `TIMESTAMP WITH TIME ZONE`: whether the offset a value was written
   with is kept is `[not measured]`. The converter warns about it.
5. NVARCHAR2 and NCHAR columns land in the database character set.
6. A foreign key from a `NUMBER(10)` column to a `bigint` identity key
   is refused, and one from a `bigint` column is accepted (M6).
   pgrecon writes `bigint` for an identity column and for the columns
   that reference it, so both sides agree.
7. Stored code is still rewritten to plpgsql in the first slice. A
   function written with `LANGUAGE plpgsql` was created (M9); it was
   not called, so a plpgsql body reading NUMBER, VARCHAR2 and DATE
   columns is `[not measured]`.
8. The script applied to the wrong server. A Paritas script applied to
   PostgreSQL fails at the first `VARCHAR2`; the guard is there to stop
   it before that. A PostgreSQL script applied to Paritas has no guard,
   and what its types become there is `[not measured]`.

## 6. Other constructs

Which Oracle constructs Paritas refuses, beyond the NVARCHAR2 column
type (M4), is not yet measured here, so the assessment has no
Paritas-only findings yet.

## 7. First slice

One commit each, each with tests:

1. This note.
2. The target kind and `convert --target`; `postgres` output unchanged.
3. Classification of a server from its version text,
   `convert --server-version`, and the apply-time guard in a Paritas
   script.
4. The Paritas column type map of section 4.3, with the notes it drops
   and the `EMPTY_CLOB` default of section 5.
5. Date partition bounds as `TIMESTAMP` literals, found by section 9,
   M8.
6. The pre-release warning `convert` prints for a Paritas target.

## 8. To be measured

On the Paritas server, still owed:

- The guard run against a stock PostgreSQL (it must stop the script).
- `"ORDER"` as the application writes it, against a table pgrecon
  created as `"order"`, and which words need quoting in Oracle
  mode.
- Results, not only acceptance, of the transpiled views, checks and
  defaults: section 5, item 2.
- A plpgsql body run over NUMBER, VARCHAR2 and DATE columns with data.
  One was created without error (M9); none was called.
- Data load: `COPY` of ISO dates and of empty strings into the kept
  types.
- A larger schema than the example. One small dump applying clean
  says little about what a real one meets.

On Oracle Database 21c (no Oracle server was available where this
note was written, so no expected value is given):

- For each type in section 4.3, the values that distinguish the two
  sides: a DATE with a time of day, a TIMESTAMP WITH TIME ZONE read
  back with its offset, a VARCHAR2(n BYTE) filled with multibyte text
  to its limit, a NUMBER(p,s) at its bounds, a FLOAT(b) rounding case.
  The same inserts and selects are then run on Paritas and compared.
- The default of a column declared `DEFAULT EMPTY_CLOB()` after an
  insert that omits it (empty LOB against NULL).

## 9. Measured on Paritas

Measured in December 2026 on a development build of Paritas 1.0.0,
on both ports of one cluster, with the server's own `psql`, in a
scratch schema that was dropped afterwards. "Accepted" means the
statement returned no error; unless a line says more, nothing was
read back.

- M1. On both ports `select version()` returned `PostgreSQL 18.7
  (Paritas Postgres Enterprise Server 1.0.0) on <host>, compiled by
  ...`; `SHOW paritas.compatible_mode` and
  `SHOW paritas.database_mode` returned `oracle`; `SHOW
  paritas.identifier_case_switch` returned `interchange`; `SHOW
  nls_length_semantics` returned `byte`; `select
  pg_get_connection_mode()` returned `Oracle`. Both ports are in Oracle
  mode on this server.
- M2. The guard of a Paritas script (`SELECT lower(version()) LIKE ..
  \gset`, `\if`, `\else`, `\quit`, `\endif`) ran and let the script
  continue.
- M3. `CREATE TABLE t (c <type>)` was accepted for NUMBER,
  NUMBER(*,0), NUMBER(10), NUMBER(8,2), NUMBER(5,-2), FLOAT, FLOAT(53),
  BINARY_FLOAT, BINARY_DOUBLE, VARCHAR2(50 BYTE), VARCHAR2(50 CHAR),
  VARCHAR2(50), CHAR(3 BYTE), CHAR(3 CHAR), CLOB, NCLOB, BLOB, RAW(16),
  RAW, LONG, LONG RAW, DATE, TIMESTAMP(6), TIMESTAMP(3) WITH TIME ZONE,
  TIMESTAMP(6) WITH LOCAL TIME ZONE, INTERVAL YEAR(2) TO MONTH,
  INTERVAL DAY(2) TO SECOND(6) and XMLTYPE. `format_type` read back
  the same type for each, with `varchar2(50)` for the BYTE and the
  unitless form and `varchar2(50 char)` for the CHAR form. A DATE
  written with `TO_DATE('2026-03-15 13:45:10', ..)` read back with its
  time of day.
- M4. `CREATE TABLE t (c NVARCHAR2(20))` failed with ORA-00902.
- M5. `CREATE TABLE "order" (c NUMBER)` created a table whose
  `pg_class.relname` is `ORDER`.
- M6. With `id bigint GENERATED BY DEFAULT AS IDENTITY` as primary
  key (accepted), a foreign key from a `NUMBER(10)` column to it
  failed: "incompatible types: number and pg_catalog.int8". The same
  key from a `bigint` column was accepted.
- M7. `c CLOB DEFAULT ''` was accepted and `INSERT .. DEFAULT VALUES`
  stored NULL. `c NUMBER(10) DEFAULT nextval('s1')` was accepted and
  the insert stored 1. `b NUMBER(8,2) GENERATED ALWAYS AS (a * 2)
  STORED` was accepted.
- M8. With `d DATE` as range partition key, `FOR VALUES FROM
  (MINVALUE) TO ('2025-01-01 00:00:00')` failed with ORA-01830. The
  same bound as `TIMESTAMP '2025-01-01 00:00:00'` and as `TO_DATE(..)`
  was accepted, and rows at 12:29:59 and 12:30:00 on a boundary day
  went to different partitions. With a `TIMESTAMP(6)` key both the
  bare string and the `TIMESTAMP` literal were accepted.
- M9. The script `pgrecon convert --target paritas` writes for
  `examples/dump_oracle21c` (41 statements: 9 tables, 7 partition
  children, constraints, an index, a sequence, 2 views, a synonym
  view, a materialized view, a plpgsql function, comments) applied
  with no error once M8 was fixed. Before the fix the 7 partition
  children failed and everything else applied.
