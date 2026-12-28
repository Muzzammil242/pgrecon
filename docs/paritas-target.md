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
  M34, and a statement elsewhere in the note names the number.
- `[not measured]` - it has not been run here. It is an assumption
  the design leans on, to be measured before anyone relies on it.

The behaviour of any construct on Paritas that this note does not
mention is not yet measured here either.

Statements about Oracle behaviour in this note come from pgrecon's
existing rules and code. One expected Oracle value is added to them:
`CAST(7.5 AS NUMBER)` is 7.5 on Oracle Database 21c. It was not run
where this note was written. Where a decision needs another, it is
listed in section 8 for a run against Oracle Database 21c.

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
     at apply time. It stops the apply when the server is not Paritas
     in Oracle mode, before the first `CREATE`.

## 4. Stage by stage

### 4.1 Connection and identification

- The version text is `PostgreSQL 18.x (Paritas Postgres Enterprise
  Server 1.0.0) on <host>, compiled by ...`; the substring `Paritas
  Postgres Enterprise Server` identifies the product (M1).
- `SHOW paritas.compatible_mode` gives `oracle` in an Oracle cluster
  (M1).
- Both ports of the measured cluster (`port` and `paritas.port`)
  reported Oracle mode (M1).
- Apply the script through the Oracle port, the one `paritas.port`
  names, of a server in Oracle mode:
  `psql -h <host> -p <Oracle port> -d <database> -f schema_pg.sql`.
  The guard goes on only when `version()` names Paritas and
  `current_setting('paritas.compatible_mode', true)` is `oracle`; a
  server that does not know the setting gives NULL, which counts as
  no. The guard cannot tell the two ports of an Oracle-mode server
  apart (M1), so the port is for the reader to get right.
- A script the guard stops ends in an error that says why, and `psql`
  ends with status 3 (M36), so a caller sees that nothing was applied.
  A script that goes on keeps the caller's own `ON_ERROR_STOP`; set it
  to stop at the first statement the server refuses.
- The guard uses `psql` meta commands (`\gset`, `\if`, `\quit`). The
  Paritas `psql` runs them (M2), and the guard stops the script on
  Paritas in PostgreSQL mode (M38) and where the setting is not known
  (M35). That it stops the script on a stock PostgreSQL is
  `[not measured]`.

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
| NVARCHAR2(n) | varchar(n) | NVARCHAR2(n), with a note | accepted, n counts characters (M32); refused by earlier builds (M4) |
| NCHAR(n) | char(n) | NCHAR(n), with a note | accepted, n counts characters (M32); bytes on earlier builds (M15) |
| CLOB, NCLOB, BLOB | text, text, bytea | unchanged | accepted (M3) |
| RAW(n) | bytea | RAW(n) | accepted (M3) |
| LONG, LONG RAW | text, bytea | unchanged | accepted (M3); usable in conditions (M16) |
| DATE | timestamp(0), with a note | DATE, no note | accepted, keeps the time of day (M3) |
| TIMESTAMP(n) | timestamp(n), 6 at most | TIMESTAMP(n), 6 at most | (6) accepted (M3); above 6 rounded to 6 (M17) |
| TIMESTAMP(n) WITH TIME ZONE | timestamptz(n) | unchanged, with a note | accepted (M3); instant kept, offset not (M18) |
| TIMESTAMP(n) WITH LOCAL TIME ZONE | timestamptz(n), with a note | unchanged | accepted (M3) |
| INTERVAL YEAR(n) TO MONTH | interval year to month | unchanged | accepted (M3) |
| INTERVAL DAY(n) TO SECOND(m) | interval day to second(m) | unchanged, m 6 at most | accepted (M3) |
| XMLTYPE | xml, with a note | XMLTYPE, with a note | accepted (M3); method calls refused (M19) |
| ROWID, UROWID, BFILE, SDO_GEOMETRY, user types | residue | residue | `[not measured]` |

"Accepted" is a `CREATE TABLE` that returned no error. The notes the
converter attaches to NVARCHAR2, to NCHAR, to TIMESTAMP precision and
offsets, and to XMLTYPE state what was measured (M17, M18, M19, M32).
One thing in them is still open, XML schemas, and the XMLTYPE note
says so with "not yet checked on a Paritas server". A LONG or LONG
RAW column carries no note (M16).

Consequences:

- The length semantics of VARCHAR2 and CHAR are always written out, so
  the result does not depend on the server's `nls_length_semantics`, and
  the residue note about BYTE-sized columns accepting more text than
  Oracle is not needed for Paritas.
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

Apart from the column types, the spelling of names (section 5, item
1), division and a cast to `NUMBER` (section 5, item 2) and the
units of section 4.5, everything is written as for PostgreSQL.
These forms were applied to the server:

| Oracle form | What is written | On Paritas |
|---|---|---|
| `DEFAULT seq.NEXTVAL` | `DEFAULT nextval('seq')` | accepted (M7) |
| Range and list partitions without INTERVAL | `PARTITION BY` + `PARTITION OF` children; a date bound is a `TIMESTAMP` literal | accepted (M8, M9) |
| Range partitions with INTERVAL | Oracle's partition list and its `INTERVAL` clause | accepted; the server makes the next partition itself (M30) |
| Hash partitions, on either level | Oracle's partition list | accepted; rows stand where `ORA_HASH` puts them (M31) |
| `CREATE SYNONYM` | a view over the target, or residue | view accepted (M9) |
| `CONNECT BY` in a view | `WITH RECURSIVE` | accepted (M9) |
| Materialized view with BUILD / REFRESH | PostgreSQL form | accepted (M9) |
| `EMPTY_CLOB()`, `EMPTY_BLOB()` defaults | dropped, see section 5, item 3 | M7 |
| Virtual column | `GENERATED ALWAYS AS (expr) STORED` | accepted (M7) |
| Database links | commented scaffold, residue | nothing is applied |
| Storage clauses, tablespaces | never emitted | nothing is applied |
| Identity column on bigint | unchanged | accepted (M6); on NUMBER `[not measured]` |

Whether Paritas would also take the Oracle form of the other rows is
`[not measured]`. Until it is, the PostgreSQL form is the one known to
apply.

Partitions in Oracle's words need the build of M30. The name of each
partition is quoted and its bound is the text the dictionary holds.
Limits, each with a residue line where the converter can see it:

- An interval or hash key that is an identity column is written as
  `bigint`, and the server refuses both there (M30, M31). So it does
  a hash key of a national type, subpartitions below hash partitions,
  and a list key of more than one column `[not measured]`. Such a
  table is written as for PostgreSQL: it loses the interval, or its
  rows may stand in another hash partition than on Oracle.
- A table whose dump lacks a partition bound, or holds one cut off,
  is written without partitions, as for PostgreSQL, and so is one
  whose key is a virtual column or was not converted. The residue
  names what is at fault and the interval that is lost with it.
- A partition the server makes in a table with subpartitions gets one
  subpartition for every value. The dump does not hold the table's
  subpartition template.
- A row that needs a new partition is refused with ORA-00054 in the
  transaction that created the table (M30). The script commits each
  statement, so a load that follows it is not affected; `psql
  --single-transaction` over both is.
- An `UPDATE` that would move a row to another partition is refused
  with ORA-14402, also after `ALTER TABLE .. ENABLE ROW MOVEMENT`
  (M30). The dump does not hold a table's row movement setting, so
  the residue does not say which tables had it on.

### 4.5 Conversion: what is kept as Oracle wrote it

For PostgreSQL every package and object type is residue, and so is a
trigger that runs in an autonomous transaction. For a Paritas target
these are written into the script as the Oracle source holds them:

| Oracle unit | What is written | On Paritas |
|---|---|---|
| Package specification and body | `CREATE OR REPLACE` and the source text, ended by `/` | created and called (M24, M28); see the refusals below |
| Object type, with its body | the same; `TABLE OF` and `VARRAY` types too | created and used as column types (M25, M28) |
| Trigger with `PRAGMA AUTONOMOUS_TRANSACTION` | the same, and `ALTER TABLE .. DISABLE TRIGGER` when Oracle had it disabled | created; the row it writes stays when the firing statement is rolled back (M29); an earlier build did not know the pragma (M26) |
| Function or procedure that calls a supplied package the server has | the same, when nothing else in it is in the way | created (M33) |
| Function that lets NO_DATA_FOUND out | the same | gives NULL when called from SQL; the PL/pgSQL form raises an error (M34) |
| Procedure with COMMIT or ROLLBACK and an exception handler | the same | runs; the PL/pgSQL form undid its work and reported nothing (M34) |
| Global temporary table | a plain table and a residue line, as for PostgreSQL | the Oracle form makes a table that lasts one session (M23) |

Only two things are changed in a kept unit: `CREATE OR REPLACE` is put
in front of the text, and the owner is taken out of the unit's header
(and out of a trigger's `ON owner.table`), because the script creates
everything in one schema. The body is not read.

Order in the script: type specifications come before the tables, in
the order their dependencies need, so that a column can be of a kept
type. Package specifications, then type bodies, then package bodies
come after the views and before the converted functions.

A unit is declined, with a residue line, when its source is missing
or wrapped, when it is code Oracle generated itself, when a type was
changed by `ALTER TYPE` after it was created (its source then holds
more than one statement), or when it uses a type that was itself
declined.

The supplied packages in question are `DBMS_CRYPTO`, `DBMS_SQL`,
`DBMS_TRANSACTION`, `UTL_COMPRESS`, `UTL_ENCODE`, `UTL_FILE`,
`UTL_MATCH` and `UTL_URL`, and the function `ORA_HASH`. A unit that
calls a member the server does not run is declined and the residue
names the member: `DBMS_SQL.RETURN_RESULT` and `GET_NEXT_RESULT`, and
`SAVEPOINT`, `ROLLBACK_SAVEPOINT`, `PURGE_MIXED` and
`PURGE_LOST_DB_ENTRY` of `DBMS_TRANSACTION` (M33). Two packages need
more than the script holds, and the residue says so: `UTL_FILE` opens
files through DIRECTORY objects, and `DBMS_CRYPTO` is closed to
everyone but the administrator until it is granted.

Limits of this slice:

- A trigger or view that calls a supplied package is still declined.
  Its residue line says the server has the package.
- NULL for a missing row covers the function SQL calls. When that
  function calls a second one and the exception comes from there, the
  query fails with ORA-01403 (M34).
- A procedure that ends a transaction works only when it is called
  outside an open one, in either form (M34).
- A function, procedure, trigger or view that calls a kept package or
  uses a kept type is still declined, as it is for PostgreSQL. The
  residue line says the unit it leans on is kept.
- A kept unit is not checked against what the server takes. A unit
  the server refuses fails when the script is applied (section 5,
  item 9).
- A name qualified with the owner inside a kept body is left as
  written.
- A global temporary table is not passed through. The server takes
  `CREATE GLOBAL TEMPORARY TABLE`, with a warning, and makes a table
  that is gone when the creating session ends (M23). A script that
  created it that way would leave nothing behind, so the table is
  written as a plain table and the residue says why.

Later slices, in the order they are worth doing, each only after
measurement:

1. Stand-alone functions, procedures and ordinary triggers kept as
   Oracle source, and the callers of kept units. This is the largest
   gain and the largest risk, because a unit that compiles can still
   behave differently.
2. Views, check conditions and column defaults kept as Oracle text
   instead of going through the PostgreSQL transpiler.
3. Sequences with their Oracle options and grants: `[not measured]`.

### 4.6 Data load

Not changed in the first slice; `runbook` still writes PostgreSQL
artifacts. What a later `runbook --target paritas` has to allow for:

- Date text. `COPY` reads a DATE in the session's `nls_date_format`,
  which was `YYYY-MM-DD` on the measured server. A value with a time
  of day is refused until the session sets a format that has one, and
  `COPY .. TO` writes a DATE in the same format, so with the default
  it drops the time of day (M13). A load has to set the format first.
- Empty strings. An unquoted empty CSV field arrives as NULL. A quoted
  empty field arrives as a value of length 0 that is not NULL, which
  an `INSERT` of `''` cannot make (M14). The data has to be written
  with empty strings unquoted.
- Byte widths hold: text that does not fit a `VARCHAR2(n BYTE)` in
  bytes is refused by `COPY` (M15).
- Rows are routed to date partitions by `COPY`, and identity and
  generated columns can be left out of the column list (M13).

Whether ora2pg can load into the Oracle types is `[not measured]`.

### 4.7 Validation

Not changed in the first slice. The Oracle-side row count script is
unchanged. The target-side script keeps using `pg_catalog`, which the
measurements in section 9 read without trouble. What "the schema
applied with no error" proves for stored code on Paritas is
`[not measured]`.

## 5. What can break

1. Quoted identifiers. For PostgreSQL pgrecon folds names to lower
   case and quotes a name only when it must (`"order"`). On the
   measured cluster `identifier_case_switch` is `interchange` (M1): a
   quoted name in one case is stored in the other, and a mixed-case
   name is stored as written (M12). A table created as `"order"` is
   not the one the application's `"ORDER"` looks for; a table created
   as `"ORDER"`, the Oracle spelling, is (M12). So for a Paritas
   target a name that needs quotes is written in its Oracle spelling:
   `"ORDER"`, `"note"` for a column Oracle holds in lower case,
   `"My Table"`. A name that needs none is written bare in lower case,
   and is found also when the application quotes it in upper case (M9,
   M12). Role names follow the same rule (M22). The words that need
   quotes are pgrecon's list for PostgreSQL and 39 more that the
   server refused bare (M21); a script written this way applied and
   its names were found by their Oracle spellings (M22). Three limits
   remain. A name that needs quotes on the target and stands unquoted
   in a stored code body is left as written, for both targets. The
   check for two names that would collide still folds names as
   PostgreSQL does, so on Paritas it can refuse a pair such as `EMP`
   and `"emp"` that would not collide there. And `"ROWID"` is refused
   as a column name (M21).
2. Expressions written for PostgreSQL. Views, check conditions and
   defaults still pass through the PostgreSQL transpiler. Rewrites that
   make up for PostgreSQL semantics (NULL-safe `||`, day arithmetic as
   intervals, `DECODE` as `CASE`) run on a server in Oracle mode. The
   example's views returned the rows worked out by hand from the data
   (M10). Division is the exception. For PostgreSQL the converter
   casts the numerator to `DECIMAL`, so that two integers do not
   divide as integers. On Paritas `DECIMAL` has no fractional digits
   and the cast rounded the numerator: the example's generated column
   held 216.54 where the source expression gives 215.54 (M11). The
   server divides every numeric type tried as Oracle does (M20), so
   for a Paritas target a division is written without a cast, and the
   column then held 215.54 (M22). A cast the source itself wrote has
   the same trap. The parser reads `NUMBER`, `NUMERIC` and `DECIMAL`
   as one type and the writer spells it `DECIMAL`, so `CAST(x AS
   NUMBER)` used to reach the server as `CAST(x AS DECIMAL)` and
   7.5 became 8. For a Paritas target a `NUMBER` written without
   digits, `NUMBER(*)` included, is now written `NUMBER`, in a
   view, a materialized view, a check condition, a default and an
   index expression; the cast then kept 7.5, -7.5, 0.5 and a
   38-digit whole number as they are (M27, M28). `NUMBER(p)` and
   `NUMBER(p,s)` are written `DECIMAL(p)` and `DECIMAL(p, s)` as
   before. A cast the source wrote as `DECIMAL` or `NUMERIC`
   without digits stays `DECIMAL` and answers a whole number on
   the server (M27); what Oracle answers for it is
   `[not measured]`. The other rewrites are `[not measured]`.
3. `EMPTY_CLOB()` and `EMPTY_BLOB()` defaults become `''` for
   PostgreSQL. On Paritas a column with `DEFAULT ''` stores NULL (M7),
   not an empty LOB, so for a Paritas target such a default is dropped
   with a residue note instead.
4. `TIMESTAMP WITH TIME ZONE`: the instant is kept, the offset a value
   was written with is not; it reads back in the session time zone
   (M18). The converter warns about it.
5. NVARCHAR2 and NCHAR columns keep their types, and land in the
   database character set, so that set must hold their characters.
   The width counts characters (M32). Builds before the one of M30
   refuse `NVARCHAR2` (M4) and count the width of `NCHAR` in bytes
   (M15); a script written now needs the later build.
6. A foreign key from a `NUMBER(10)` column to a `bigint` identity key
   is refused, and one from a `bigint` column is accepted (M6).
   pgrecon writes `bigint` for an identity column and for the columns
   that reference it, so both sides agree.
7. Stand-alone functions and procedures and ordinary triggers are
   still rewritten to plpgsql, but for those section 4.5 keeps. The
   example's one function, a count over a NUMBER column, was created and
   returned the right counts (M9, M10). Bodies that read VARCHAR2 and
   DATE columns or raise errors are `[not measured]`.
8. The script applied to the wrong server. A Paritas script applied to
   PostgreSQL fails at the first `VARCHAR2`; the guard is there to stop
   it before that. A PostgreSQL script applied to Paritas has no guard,
   and what its types become there is `[not measured]`.
9. A kept unit the server refuses. The text of a package, a type or
   an autonomous trigger goes into the script unread, so whatever
   the server does not take fails at apply time and not before.
   Section 6 lists what the measured builds refused, and it
   depends on the build. A kept function or procedure can be refused
   in the same way. The example's package body declares a
   collection of a cursor's row type. The earlier of the two
   builds refused the body, so the example script applied there
   with that one error (M28); on the later build it applied with
   none (M29). A unit can also be created and still not work: on
   the earlier build the autonomous trigger was created with a
   compilation warning and failed when it fired (M26).

## 6. Other constructs

Three development builds were measured, each later than the one
before. The first refused these, each written as Oracle writes it;
the last two columns say what the later ones did.
The assessment does not look for them yet, so it has no
Paritas-only findings. What Oracle answers for the two marked lines
is `[not measured]`; the others are forms Oracle's own
documentation gives, and none of them was run on Oracle here.

| Statement | The server's answer | Later build (M29) | Third build (M30 to M34) |
|---|---|---|---|
| `CREATE TABLE t (c NVARCHAR2(20))` | ORA-00902 (M4) | not tried | accepted (M32) |
| `PRAGMA AUTONOMOUS_TRANSACTION;` in a trigger or a procedure | `WARNING: compilation error`, `HINT: type "autonomous_transaction" does not exist`; the unit is created and fails when used, with ORA-04098 for the trigger and ORA-06575 for the procedure (M26) | works: the row written stays after a rollback | not tried alone; the example's trigger is created |
| `CREATE GLOBAL TEMPORARY TABLE .. ON COMMIT DELETE ROWS` | accepted with `WARNING: GLOBAL is deprecated in temporary table creation`; another session gets `relation .. does not exist` (M23) | the same warning | the same: warning, and gone in the next session |
| `l_row c%ROWTYPE;` and `TYPE t IS TABLE OF c%ROWTYPE;` where `c` is a cursor declared in the same block | `relation "c" does not exist`; an error for a package body, a compilation warning for a procedure, which then fails with ORA-06575 (M28) | works | not tried alone; the example's package is created |
| `CURSOR c RETURN emp%ROWTYPE;` in a package specification | `syntax error at or near "return"` (M24) | the same | the same |
| `TYPE t_cur IS REF CURSOR;` in a package specification | `syntax error at or near "ref"` (M24) | the same | accepted |
| `ALTER TRIGGER t ENABLE;` | `syntax error at or near "ENABLE"`; `ALTER TABLE .. DISABLE TRIGGER t` works (M26) | the same, also for `DISABLE` | the same, also for `DISABLE` |
| A type method that reads `addr.city`, an attribute of an attribute, without `SELF` | created; the call fails with `"addr"."city": invalid identifier`; `SELF.addr.city` works (M25) | the same | the same |
| `SELECT pk.c_rate FROM dual`, a package constant read in SQL | `"pk"."c_rate": invalid identifier` (M24); Oracle `[not measured]` | the same | the same |
| `CAST(7.5 AS DECIMAL)`, `AS NUMERIC`, `AS DEC`, `AS DECIMAL(*)` | 8 (M27); Oracle `[not measured]` | 8 | 8; `AS DECIMAL(*)` not tried |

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
7. The type notes of section 4.3 stated as what was measured, M15 to
   M19.
8. Names that need quotes in their Oracle spelling, and division
   without a cast: section 5, items 1 and 2.
9. Packages, object types and autonomous triggers kept as Oracle
   wrote them: section 4.5.
10. A cast to `NUMBER` without digits written as `NUMBER`: section
    5, item 2.
11. The INTERVAL clause and hash partitions in Oracle's words, and
    NVARCHAR2 and NCHAR kept: sections 4.3 and 4.4.
12. Functions and procedures kept as Oracle wrote them where the
    PL/pgSQL form would act otherwise or where they call a supplied
    package the server has: section 4.5.

## 8. To be measured

On the Paritas server, still owed:

- The guard run against a stock PostgreSQL (it must stop the script).
- Results of the rewrites the example does not use: NULL-safe `||`,
  day arithmetic, `DECODE`, and check conditions and defaults that
  hold expressions: section 5, item 2.
- plpgsql bodies beyond a count: VARCHAR2 and DATE columns, raised
  errors.
- Kept units beyond the few of M24 to M29: a package that holds a
  cursor variable, a pipelined function, a type with a map or order
  method, a nested table stored with its own storage clause.
- XML schemas, and a load through ora2pg.
- `UTL_FILE` reading or writing a file: it needs a DIRECTORY object,
  which lives outside a scratch schema, so none was created. Only the
  refusal of a missing one was seen (M33).
- `GRANT EXECUTE ON DBMS_CRYPTO`, and any kept unit run by a user who
  is not the administrator.
- National strings in a database whose character set is not UTF8.
- A larger schema than the example. One small dump applying clean
  says little about what a real one meets.

- The role statements of a converted script (`CREATE ROLE` behind a
  check of `pg_roles`, and `GRANT`). A role lives outside a scratch
  schema, so none was created; only the spelling rule was measured
  (M22).

Known and not yet fixed in the converter:

- A cast the source wrote as `DECIMAL` or `NUMERIC` without digits
  is written `DECIMAL` and answers a whole number on Paritas (M27).
  It is left so until Oracle's answer is measured.
- `NUMBER(*,s)` in a cast is written `DECIMAL(*, s)`, for both
  targets. `CAST(7.5 AS NUMBER(*,1))` as Oracle writes it returned
  7.5 on Paritas (M27); the written form was not tried.
- `TO_NUMBER(x)` is written `CAST(x AS DOUBLE PRECISION)`, for both
  targets.
- The callers of a kept package or type are declined (section 4.5).
- A kept unit is not checked for what the server refuses (section
  5, item 9), and a name qualified with the owner inside it is left
  as written.
- The inventory does not hold whether a global temporary table
  keeps its rows to the end of the transaction or of the session, a
  table's row movement setting, its subpartition template, or the
  DIRECTORY objects.
- Supplied packages outside the list of section 4.5 are still
  reported as something to map to PostgreSQL; whether the server has
  them is `[not measured]`.
- A name that needs quotes on the target and stands unquoted in a
  stored code body is left as written (section 5, item 1).
- The check for colliding names folds names as PostgreSQL does
  (section 5, item 1).

On Oracle Database 21c (no Oracle server was available where this
note was written, so no expected value is given):

- For each type in section 4.3, the values that distinguish the two
  sides: a DATE with a time of day, a TIMESTAMP WITH TIME ZONE read
  back with its offset, a VARCHAR2(n BYTE) filled with multibyte text
  to its limit, a NUMBER(p,s) at its bounds, a FLOAT(b) rounding case.
  The same inserts and selects are then run on Paritas and compared.
- The default of a column declared `DEFAULT EMPTY_CLOB()` after an
  insert that omits it (empty LOB against NULL).
- `CAST(v AS NUMBER)` for -7.5, 0.5, a 38-digit whole number and
  NULL, and `CAST(7.5 AS DECIMAL)`, `CAST(7.5 AS NUMERIC)` and
  `CAST(7.5 AS NUMBER(*))`. Only 7.5 for `CAST(7.5 AS NUMBER)` is
  given (section 2).
- `SELECT pk.c_rate FROM dual` for a constant of a package.
- `ORA_HASH` and the hash partition of a set of numbers, strings and
  dates, to compare with the placement of M31.

## 9. Measured on Paritas

Measured in December 2026 on a development build of Paritas 1.0.0,
on both ports of one cluster, with the server's own `psql`, in a
scratch schema that was dropped afterwards. "Accepted" means the
statement returned no error; unless a line says more, nothing was
read back. M10 to M28 were run through the Oracle port, in a UTF8
database; "two-byte character" there means a letter that takes two
bytes in UTF8. M29 was run the same way on a later development
build of the same version, and M30 to M34 on a third, later than
both, all in December 2026. Everything from M10 on was run through the
Oracle port, and so is every later check, but for what M37 and M38
say about a server in PostgreSQL mode.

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
- M10. The example's tables were given rows: 4 departments and 5
  employees, one without a department, in a three-level hierarchy.
  The view with the outer join returned 5 rows with a NULL department
  name for that employee. The `CONNECT BY` view returned the 5 rows
  with depths 1, 2, 2, 2, 3 and the path `/KING/JONES/SCOTT` for the
  deepest. The synonym view counted 5. The materialized view was
  empty until `REFRESH MATERIALIZED VIEW`, then returned the two
  department totals worked out by hand. The function returned 2, 2
  and 0 for three departments. A row breaking the check constraint
  and one breaking the foreign key were refused. A row that leaves
  out the DATE column with `DEFAULT CURRENT_TIMESTAMP` got today's
  date with a time of day. The identity column gave 1 and 2.
- M11. The example's virtual column is `ROUND("NET_AMOUNT" * (1 +
  "VAT_RATE" / 100), 2)` in the source. The converter writes `ROUND(
  net_amount * (1 + CAST(vat_rate AS DECIMAL) / 100), 2)`. With 200.50
  and 7.5 the column held 216.54. On the same server the expression
  without the cast returned 215.54, `CAST(7.5 AS DECIMAL)` returned
  8, `CAST(7.5 AS NUMBER)` returned 7.5, and `7 / 2` returned 3.5.
- M12. A table created as `"order"` has `relname` `ORDER`; it was
  found as `"order"` and not as `"ORDER"` or `"Order"`. A table
  created as `"ORDER"` has `relname` `order`; it was found as
  `"ORDER"` and not as `"order"`. The table created as unquoted `emp`
  was found as `"EMP"` and not as `"emp"`. `"MixedCase"` was stored
  and found only as written. Columns created as `"GROUP"`, `"Mixed"`
  and `"lower"` were stored as `group`, `Mixed` and `LOWER`, and each
  was found by the spelling it was created with. `"My Table"` and
  `"A$B#1"` worked quoted; unquoted `a$b#1` was a syntax error.
- M13. `SHOW nls_date_format` returned `YYYY-MM-DD`. `COPY` of the
  text `2025-01-15 13:45:00` into a DATE column failed with
  ORA-01830, and a date without a time loaded as midnight. After
  `ALTER SESSION SET nls_date_format = 'YYYY-MM-DD HH24:MI:SS'` the
  same file loaded with its time of day, as did a date without a time
  in that file, and `COPY .. TO` wrote the DATE with its time. Under
  the default format `COPY .. TO` wrote a DATE holding 13:45:10 as
  `2025-01-15`. Four
  rows copied into the date-partitioned table landed in the
  partitions their dates belong to, among them 23:59:59 on the last
  day of a partition and 00:00:00 on the first day of the next; a row
  past the last bound was refused. A `COPY` that left the identity
  and the generated column out of its column list filled both.
- M14. `INSERT` of `''` into a VARCHAR2 column stored NULL. From a
  CSV file an unquoted empty field stored NULL, and a quoted empty
  field stored a value for which `IS NULL` is false and `LENGTH` is
  0.
- M15. A `VARCHAR2(10 BYTE)` column refused 11 one-byte characters
  and 10 two-byte characters, and took 5 two-byte characters (`LENGTH`
  5, `LENGTHB` 10). `CHAR(10 CHAR)` and `VARCHAR2(10 CHAR)` took 10
  two-byte characters and refused 11. `NCHAR(10)`, `NCHAR` and
  `NCLOB` were accepted as column types. The `NCHAR(10)` column took
  10 one-byte characters and 5 two-byte ones, and refused 6 two-byte
  ones with "value too long for type char(10 byte)".
- M16. On a LONG column `=`, `LIKE`, `LENGTH`, `SUBSTR`, `UPPER`,
  `||`, `GROUP BY`, `DISTINCT`, `ORDER BY` and `CREATE INDEX` all
  worked, and a table with two LONG columns was accepted. On a LONG
  RAW column `=` and `LENGTH` worked.
- M17. `TIMESTAMP(9)` was accepted as a column type with a warning
  that the effective number of fractional digits is 6. Written into
  a `TIMESTAMP(6)` column, `.123456789` read back as `.123457`,
  `.1234566` as `.123457`, `.1234555` as `.123456`, `.1234565` as
  `.123456` and `.1234575` as `.123458`; `23:59:59.9999995` on 31
  December read back as midnight on 1 January. `TO_TIMESTAMP` with
  `FF9` gave the same as the literal. `INTERVAL DAY(2) TO SECOND(9)`
  was accepted, and an interval literal with seven fractional digits
  was rounded the same way.
- M18. Into a `TIMESTAMP(6) WITH TIME ZONE` column, 10:00 at `+05:00`
  and 10:00 at `-08:00` were written. With the session time zone at
  UTC they read back as `05:00:00 +00:00` and `18:00:00 +00:00`.
  With the session in a zone five hours behind UTC they read back as
  `00:00:00 -05:00` and `13:00:00 -05:00`. A `WITH LOCAL TIME ZONE`
  column showed the same instants in the session zone.
- M19. An XMLTYPE column took `XMLType('<a>..</a>')` and a bare
  string. The method calls `t.x.getStringVal()`, `t.x.getClobVal()`,
  `t.x.extract(..)` and `t.x.existsNode(..)` failed with "cross-
  database references are not implemented". `EXTRACT(x, path)`
  returned the node, `EXTRACTVALUE(x, path)` its text and
  `EXISTSNODE(x, path)` 1. `XMLTABLE(.. PASSING x ..)` and
  `XMLSERIALIZE(CONTENT x ..)` failed because the argument is not of
  type `xml`, and `XMLQUERY(.. PASSING x ..)` was a syntax error.
  `XMLType('<a><b>')` and `XMLType('not xml')` were stored without an
  error. `XMLELEMENT("row", ..)` produced an element named `ROW`.
- M20. `7 / 2` returned 3.5. With 7 in a column of each of NUMBER,
  NUMBER(10,0), INTEGER, BIGINT, SMALLINT and a BIGINT identity
  column, `c / 2` returned 3.5. `CAST(7 AS INTEGER) / 2` returned 3.5
  and `CAST(7.5 AS NUMBER) / 2` returned 3.75.
- M21. 608 words were tried bare as a table name and as a column
  name, and quoted in upper case as a column name: the server's own
  key word list, Oracle's reserved words and the words pgrecon quotes
  for PostgreSQL. 114 were refused bare as a table name and 115 as a
  column name. They are every word pgrecon quotes for PostgreSQL and
  39 more: `authorization`, `binary`, `binary_double_infinity`,
  `binary_double_nan`, `binary_float_infinity`, `binary_float_nan`,
  `collation`, `concurrently`, `cross`, `current_catalog`,
  `current_schema`, `freeze`, `full`, `ilike`, `infinite`, `inner`,
  `is`, `isnull`, `join`, `left`, `like`, `minus`, `nan`, `natural`,
  `nocopy`, `nocycle`, `notnull`, `outer`, `overlaps`, `right`,
  `rowid`, `rownum`, `similar`, `sysdate`, `system_user`,
  `systimestamp`, `tablesample`, `values`, `verbose`. Every word was
  accepted quoted in upper case but `ROWID`, which as a column name
  conflicts with a system column. Words Oracle reserves and the
  server took bare include `date`, `number`, `level`, `comment` and
  `size`.
- M22. After the changes of section 5, items 1 and 2, a script
  converted from an inventory with a table `ORDER`, its columns
  `LEFT` and lower-case `note`, a mixed-case table with a column
  `LIMIT`, a generated column, a check and an index expression that
  divide, a view and a `CONNECT BY` view applied with no error (11
  statements; its role and grant statements were left out). The
  table was found as `"ORDER"` and not as `"order"`, the column as
  `"note"` and not as `"NOTE"`. The generated column `net * (1 + rate
  / 100)` held 215.53750 for 200.50 and 7.5, the check `"LEFT" / 2 >
  0` refused a row with 0, and the hierarchy view returned the three
  rows worked out by hand. The example script of M9 applied again
  with no error and its generated column held 215.54 for the values
  of M11. A sequence created as `"GROUP"` answered
  `nextval('"GROUP"')`. `SET ROLE` with the session's own role name
  quoted in upper case was accepted, and quoted in lower case failed
  with "does not exist".
- M23. `CREATE GLOBAL TEMPORARY TABLE g (..) ON COMMIT DELETE ROWS`
  was accepted with "WARNING: GLOBAL is deprecated in temporary table
  creation". The table was usable in the session that created it. A
  second session got "relation "g" does not exist".
- M24. A package specification and body with a variable, a constant,
  a record type, two subprograms of one name, an initialization block
  and a variable that kept its value between calls in a session were
  created and worked, also with the package name quoted in upper case
  in both headers. A view and a function called a package function;
  the function worked written as Oracle writes it and written in
  plpgsql. In a specification `CURSOR c_emp RETURN emp%ROWTYPE;`
  failed with "syntax error at or near "return"" and `TYPE t_cur IS
  REF CURSOR;` with "syntax error at or near "ref"". `SELECT
  pk1.c_rate FROM dual`, for a constant of the package, failed with
  ""pk1"."c_rate": invalid identifier".
- M25. An object type with a member function and a static function
  and its body, a type `UNDER` a `NOT FINAL` type, a `TABLE OF
  NUMBER` type and a `VARRAY(5) OF VARCHAR2(10)` type were created;
  the last two answered `CREATE DOMAIN`. Tables with columns of the
  object type, the varray and the nested table type were created
  with no storage clause for the nested table. A row was inserted
  with the type constructors and `c.addr.city` read the attribute
  back. A method whose body read `addr.city`, an attribute of an
  attribute, without `SELF` was created and failed when called with
  ""addr"."city": invalid identifier"; with `SELF.addr.city` it
  returned the value.
- M26. A row trigger written as Oracle writes it was created and
  fired. `ALTER TABLE acct DISABLE TRIGGER acct_aud` worked; `ALTER
  TRIGGER acct_aud ENABLE` failed with "syntax error at or near
  "ENABLE"". With `PRAGMA AUTONOMOUS_TRANSACTION;` in the declaration
  part the trigger was created with "WARNING: compilation error" and
  "HINT: type
  "autonomous_transaction" does not exist", and the insert that
  fired it failed with "ORA-04098: trigger .. is invalid and failed
  re-validation". A procedure with the pragma was created with the
  same warning and its call failed with ORA-06575. So on this build
  an autonomous transaction was not run at all; M29 has the later
  build.
- M27. `CAST(v AS NUMBER)` returned 7.5 for 7.5, -7.5 for -7.5, 0.5
  for 0.5, 12345678901234567890123456789012345678 for that number
  and NULL for NULL. `CAST(7.5 AS NUMBER(*))` and `CAST(7.5 AS
  NUMBER(*,1))` returned 7.5, `CAST(7.5 AS NUMBER(10,2))` 7.50 and
  `CAST(7.5 AS FLOAT)` 7.5. `CAST(7.5 AS DECIMAL)`, `AS NUMERIC`, `AS
  DEC`, `AS DECIMAL(*)`, `AS NUMBER(10)` and `AS INTEGER` returned 8;
  `CAST(-7.5 AS DECIMAL)` returned -8 and `CAST(0.5 AS DECIMAL)` 1.
- M28. Three sets of converted scripts were applied after the
  changes of sections 4.5 and 5, item 2.
  First, a script converted from an inventory with a package, an
  object type with a body, a varray type, tables with columns of
  those types and two autonomous triggers, one of them disabled in
  Oracle: every statement was accepted, the triggers with the
  warning of M26. A package function returned 80.0 for 100, a row
  went in through the type constructors, a method of the type
  returned the text worked out by hand, and `pg_trigger` showed one
  trigger enabled and one disabled.
  Second, five scripts, one for each value of M27, each with a view
  that selects `CAST(v AS NUMBER)`, a check `CAST(net AS NUMBER) >
  0.5`, an index on `CAST(net AS NUMBER)` and a view with the cast
  written as `NUMBER`, `NUMBER(*)`, `NUMBER(10,2)` and `DECIMAL`:
  every statement was accepted and the first view returned the five
  values of M27 unchanged. For a stored 7.55 the second view
  returned 7.55, 7.55, 7.55 and 8, and the check refused a row with
  0.25.
  Third, the example script of M9, which now holds the example's
  package, its object type and its autonomous trigger: 38 statements
  were accepted and one was refused. The package body failed with
  "relation "c_regions" does not exist"; it declares `CURSOR
  c_regions IS SELECT ..` and then `TYPE t_rows IS TABLE OF
  c_regions%ROWTYPE`. Taken alone, a record variable declared
  `c_regions%ROWTYPE` in a procedure gave the same message as a
  compilation warning and the call failed with ORA-06575, while a
  collection of a table's row type filled by `BULK COLLECT` worked.
  The type's method returned 25 for 10 at a rate of 2.5, the
  generated column held 215.54 as in M22, and a call into the
  package failed with ORA-04067 because its body does not exist.
- M29. On the later build. A trigger with `PRAGMA
  AUTONOMOUS_TRANSACTION;` that inserts a row into a second table
  and commits was created with no warning. An insert that fired it
  was rolled back: the table held no row and the second table held
  the one the trigger wrote. A procedure with the pragma, called in
  a transaction that was rolled back, left its row as well. A record
  variable and a collection of a cursor's row type, the two forms
  refused in M28, were created and ran. Still as on the earlier
  build: `ALTER TRIGGER t ENABLE` and `ALTER TRIGGER t DISABLE` were
  syntax errors, `CURSOR c RETURN emp%ROWTYPE;` and `TYPE t_cur IS
  REF CURSOR;` in a package specification were syntax errors, a
  package constant read in SQL and `addr.city` without `SELF` in a
  method were invalid identifiers, `CREATE GLOBAL TEMPORARY TABLE`
  gave its warning, and `CAST(7.5 AS DECIMAL)`, `AS NUMERIC` and `AS
  DEC` returned 8 while `CAST(7.5 AS NUMBER)` and `AS NUMBER(*)`
  returned 7.5.
  The first script of M28 applied with no error and no warning; the
  insert that fires its autonomous trigger succeeded and the row the
  trigger writes was there. The example script of M9 applied with no
  error and no warning, all 39 statements, the package body among
  them. An insert and an update of an employee in a transaction that
  was rolled back left no employee and two rows in the audit table,
  written by the example's autonomous trigger with the actions
  `INSERT` and `UPDATE` and the session user. The type's method
  returned 25 and the generated column held 215.54, as in M28. A
  call of the package procedure that inserts a sale dated today was
  refused because no partition holds today's date; the example's
  table is partitioned by interval in Oracle and the script creates
  only the partitions that existed, as its residue line says.
- M30. On the third build. The example's `sales` table, written with
  its `INTERVAL (NUMTOYMINTERVAL(1, 'MONTH'))` clause and the bounds
  as the dictionary holds them, was accepted with 7 partitions. A row
  dated 2030-01-15, years past the last bound, was taken and the
  table then had 8. The call M29 saw refused, a sale dated today,
  worked. The example script applied with no error, all 32
  statements; it is shorter than in M29 because the partitions are
  part of their table. Intervals of `NUMTODSINTERVAL(1,'DAY')` on a
  TIMESTAMP(6) key, `INTERVAL '7' DAY` and 100 on a NUMBER(10)
  identity key worked as well. A `bigint` key was refused with
  ORA-14751. A table with list or hash subpartitions was accepted,
  and a new partition came with one subpartition. An insert that
  needs a new partition failed with ORA-00054 in the transaction that
  created the table. An `UPDATE` that changes a row's partition
  failed with ORA-14402, before and after `ENABLE ROW MOVEMENT`.
  `TYPE t_cur IS REF CURSOR;` in a package specification was
  accepted; the other forms of section 6 answered as its last column
  says.
- M31. `PARTITION BY HASH (k) (PARTITION "H1", ..)` was accepted for
  keys of NUMBER, VARCHAR2, CHAR, DATE, TIMESTAMP(6), TIMESTAMP(6)
  WITH LOCAL TIME ZONE, RAW, FLOAT and BINARY_DOUBLE and for a key of
  two columns, and as the second level below range and list. Of 200
  numbers in 4 partitions, each stood in the partition with the
  number `ORA_HASH(k, 3)` gives, and so did 100 strings in 2
  partitions. That is the server agreeing with itself; no value was
  compared with Oracle. A `bigint` key and an NVARCHAR2 key were
  refused, and so were subpartitions below hash partitions, with
  ORA-00439, and a TIMESTAMP(6) WITH TIME ZONE key, with ORA-03001. The
  PostgreSQL form the converter writes for the first three, `PARTITION
  OF .. WITH (MODULUS .., REMAINDER ..)`, was accepted.
- M32. `NVARCHAR2(5)` and `NCHAR(3)` columns were accepted. They took
  5 and 3 characters of two bytes each and refused 6 and 4. A column
  of NVARCHAR2(3) took 3 characters of three bytes, was indexed and
  was found by its value.
- M33. `DBMS_CRYPTO.HASH`, `UTL_COMPRESS.LZ_COMPRESS` and
  `LZ_UNCOMPRESS`, `UTL_ENCODE.BASE64_ENCODE`, `UTL_URL.ESCAPE`,
  `UTL_MATCH.EDIT_DISTANCE`, `ORA_HASH` and
  `DBMS_TRANSACTION.LOCAL_TRANSACTION_ID` answered in a query. A
  procedure ran a query with a bind variable through `DBMS_SQL`, and
  one ended its transaction with `DBMS_TRANSACTION.COMMIT`. A
  procedure that appends a line with `UTL_FILE` was created; its call
  failed with ORA-29280 because no DIRECTORY object exists. The six
  members section 4.5 names were refused. By the catalog, `PUBLIC`
  has no right to use `DBMS_CRYPTO` and has it for the others looked
  at; `DBMS_SQL` was not among them.
- M34. A function whose `SELECT INTO` finds no row, called from a
  query, returned NULL when written as Oracle writes it, and failed
  with "query returned no rows" in PL/pgSQL. One that raises
  NO_DATA_FOUND itself returned NULL too. A function that calls the
  first made the query fail with ORA-01403, and a block that calls it
  caught NO_DATA_FOUND. A procedure with COMMIT and a handler that
  rolls back, in Oracle's words, kept the committed row and the
  handler's work. In PL/pgSQL its insert was gone after a call that
  reported no error. Called inside an open transaction, the Oracle
  form failed with "invalid transaction termination".
  A script converted from six such units was applied with no error:
  three kept units and two in PL/pgSQL were created and called, and
  the one that calls `DBMS_SQL.RETURN_RESULT` was in the residue.
- M35. On a later development build, through the Oracle port, the
  script for the example was applied with the guard that looks at the
  product and the mode: it went on, and no statement failed. The same
  script with the name of the setting changed to one the server does
  not know stopped at the guard, and the schema was still empty.
  `SET paritas.compatible_mode` was refused: the mode belongs to the
  cluster and cannot be changed for a session.
- M36. On the build of M35, with the guard that ends in an error. The
  script the guard stops (M35) was given to `psql` with `-f`, on
  standard input, and both ways again with `-1`: each time `psql`
  printed the guard's message as the error and ended with status 3,
  and the schema was empty. It was the same with
  `-v ON_ERROR_STOP=0`. The script for the example, given in the same
  four ways, went on with no error and status 0. After it
  `ON_ERROR_STOP` was what the caller had set: off when not set, `0`
  and `on`.
- M37. On the build of M35, `packages.sql` from `pgrecon flatten`,
  which writes for PostgreSQL. Two small packages in schemas with
  quoted names were created; package state was set up on first use,
  kept between calls and kept apart between the two. Two things
  failed. A call `f(5)` with overloads for a number and for text was
  "not unique". A variable named `n#1`, which `flatten` quotes in lower
  case, was not found when its package was first used. Neither
  happened on a Paritas server in PostgreSQL mode, where the same two
  scripts gave every value expected. For a Paritas target, use
  `convert`, which keeps packages as Oracle wrote them (section 4.5).
- M38. On a Paritas server created in PostgreSQL mode (`initdb -m pg`),
  the build of M35, the script for the example was given to `psql` with
  `-f`, on standard input, with `-1` and with `-v ON_ERROR_STOP=0`.
  Each time the guard stopped it with its message and `psql` ended with
  status 3, and no table or other relation was created.
