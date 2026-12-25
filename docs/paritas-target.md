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
  M22, and a statement elsewhere in the note names the number.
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
| NCHAR(n) | char(n) | CHAR(n CHAR), with a note | NCHAR accepted, its width counted in bytes (M15) |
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
offsets, and to XMLTYPE state what was measured (M4, M15, M17, M18,
M19). One thing in them is still open, XML schemas, and the XMLTYPE
note says so with "not yet checked on a Paritas server". A LONG or
LONG RAW column carries no note (M16).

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

Apart from the column types, the spelling of names (section 5, item
1) and division (section 5, item 2), everything is written as for
PostgreSQL in the first slice. These forms were applied to the
server:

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
3. Sequences with their Oracle options, global temporary tables and
   grants: all `[not measured]`.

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
   column then held 215.54 (M22). A cast the source itself wrote,
   `CAST(x AS NUMBER)`, is still written `CAST(x AS DECIMAL)` and
   rounds to a whole number there; see section 8. The other rewrites
   are `[not measured]`.
3. `EMPTY_CLOB()` and `EMPTY_BLOB()` defaults become `''` for
   PostgreSQL. On Paritas a column with `DEFAULT ''` stores NULL (M7),
   not an empty LOB, so for a Paritas target such a default is dropped
   with a residue note instead.
4. `TIMESTAMP WITH TIME ZONE`: the instant is kept, the offset a value
   was written with is not; it reads back in the session time zone
   (M18). The converter warns about it.
5. NVARCHAR2 and NCHAR columns land in the database character set. A
   column declared NCHAR(n) on the server would be n bytes wide (M15),
   so the converter writes CHAR(n CHAR).
6. A foreign key from a `NUMBER(10)` column to a `bigint` identity key
   is refused, and one from a `bigint` column is accepted (M6).
   pgrecon writes `bigint` for an identity column and for the columns
   that reference it, so both sides agree.
7. Stored code is still rewritten to plpgsql in the first slice. The
   example's one function, a count over a NUMBER column, was created
   and returned the right counts (M9, M10). Bodies that read VARCHAR2
   and DATE columns, raise errors or use packages are
   `[not measured]`.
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
7. The type notes of section 4.3 stated as what was measured, M15 to
   M19.
8. Names that need quotes in their Oracle spelling, and division
   without a cast: section 5, items 1 and 2.

## 8. To be measured

On the Paritas server, still owed:

- The guard run against a stock PostgreSQL (it must stop the script).
- Results of the rewrites the example does not use: NULL-safe `||`,
  day arithmetic, `DECODE`, and check conditions and defaults that
  hold expressions: section 5, item 2.
- plpgsql bodies beyond a count: VARCHAR2 and DATE columns, raised
  errors, packages.
- XML schemas, and a load through ora2pg.
- A larger schema than the example. One small dump applying clean
  says little about what a real one meets.

- The role statements of a converted script (`CREATE ROLE` behind a
  check of `pg_roles`, and `GRANT`). A role lives outside a scratch
  schema, so none was created; only the spelling rule was measured
  (M22).

Known and not yet fixed in the converter:

- `CAST(x AS NUMBER)` in a view, check or default is written
  `CAST(x AS DECIMAL)`, because the parser reads both as one type.
  On Paritas that rounds to a whole number (M11).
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

## 9. Measured on Paritas

Measured in December 2026 on a development build of Paritas 1.0.0,
on both ports of one cluster, with the server's own `psql`, in a
scratch schema that was dropped afterwards. "Accepted" means the
statement returned no error; unless a line says more, nothing was
read back. M10 to M22 were run on one of the two ports, in a UTF8
database; "two-byte character" there means a letter that takes two
bytes in UTF8.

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
