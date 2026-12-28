"""License exposure: the inventory's own facts, interpreted.

The inventory holds the raw facts - edition banner, cpu counts,
DBA_FEATURE_USAGE_STATISTICS - and this module maps them onto the
separately licensed options and edition limits a migration business
case turns on. No currency figure appears anywhere: prices belong
next to the actual contract, which is not in a dump.
"""

import sqlite3
from dataclasses import dataclass
from math import ceil
from pathlib import Path

# DBA_FEATURE_USAGE_STATISTICS names mapped to the separately
# licensed option whose use they evidence. Curated rather than
# exhaustive: every row is a name whose meaning is unambiguous.
_OPTION_FEATURES: tuple[tuple[str, str, str], ...] = (
    ("Partitioning (user)", "Partitioning", "Enterprise Edition option"),
    (
        "Real Application Clusters (RAC)",
        "Real Application Clusters",
        "Enterprise Edition option",
    ),
    ("Advanced Compression", "Advanced Compression", "Enterprise Edition option"),
    (
        "Active Data Guard - Real-Time Query on Physical Standby",
        "Active Data Guard",
        "Enterprise Edition option",
    ),
    ("Automatic Workload Repository", "Diagnostics Pack", "management pack"),
    ("AWR Report", "Diagnostics Pack", "management pack"),
    ("ADDM", "Diagnostics Pack", "management pack"),
    ("SQL Tuning Advisor", "Tuning Pack", "management pack"),
    ("SQL Access Advisor", "Tuning Pack", "management pack"),
    ("Automatic SQL Tuning Advisor", "Tuning Pack", "management pack"),
    ("Transparent Data Encryption", "Advanced Security", "Enterprise Edition option"),
    ("Data Redaction", "Advanced Security", "Enterprise Edition option"),
    ("Oracle Database Vault", "Database Vault", "Enterprise Edition option"),
    ("Label Security", "Label Security", "Enterprise Edition option"),
    ("OLAP - Analytic Workspaces", "OLAP", "Enterprise Edition option"),
    ("Spatial", "Spatial and Graph", "no separate license since 19c"),
)

_EDITIONS = (
    ("Enterprise Edition", "Enterprise"),
    ("Standard Edition 2", "Standard 2"),
    ("Standard Edition One", "Standard One"),
    ("Standard Edition", "Standard"),
    ("Express Edition", "Express"),
    ("Personal Edition", "Personal"),
)


@dataclass(frozen=True)
class OptionUse:
    option: str
    feature: str
    currently_used: bool
    detected_usages: int
    last_usage: str | None
    note: str


@dataclass(frozen=True)
class LicenseExposure:
    available: bool
    banner: str | None
    edition: str | None
    cpu_count: int | None
    cpu_cores: int | None
    processor_licenses: int | None
    options: tuple[OptionUse, ...]
    conflicts: tuple[str, ...]


def _to_int(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def build_license_exposure(db: Path) -> LicenseExposure:
    conn = sqlite3.connect(db)
    try:
        try:
            facts = dict(conn.execute("SELECT key, value FROM license_facts"))
            usage = conn.execute(
                "SELECT name, MAX(detected_usages),"
                " MAX(CASE WHEN currently_used = 'TRUE' THEN 1 ELSE 0 END),"
                " MAX(last_usage)"
                " FROM feature_usage GROUP BY name"
            ).fetchall()
        except sqlite3.OperationalError:
            # An inventory made before these facts existed, or a dump
            # whose account could not read the DBA views.
            return LicenseExposure(False, None, None, None, None, None, (), ())
    finally:
        conn.close()
    if not facts:
        return LicenseExposure(False, None, None, None, None, None, (), ())

    banner = facts.get("banner")
    edition = None
    for needle, label in _EDITIONS:
        if banner and needle in banner:
            edition = label
            break

    cpu_count = _to_int(facts.get("cpu_count"))
    cpu_cores = _to_int(facts.get("num_cpu_cores"))
    # The processor metric counts licenses, never money: Enterprise
    # Edition on x86 licenses cores at the 0.5 factor. Other editions
    # license by socket or not at all, so the number stays absent.
    processor = ceil(cpu_cores * 0.5) if edition == "Enterprise" and cpu_cores else None

    by_name = {row[0]: row for row in usage}
    options: list[OptionUse] = []
    for feature, option, note in _OPTION_FEATURES:
        row = by_name.get(feature)
        if row is None:
            continue
        _, detected, current, last = row
        if not current and not (detected or 0):
            continue
        options.append(
            OptionUse(option, feature, bool(current), detected or 0, last, note)
        )

    # Express bundles most Enterprise features in its own license, so
    # a conflict is only real on the Standard editions, where the
    # option cannot be licensed at any price.
    conflicts = tuple(
        f"{o.option} shows usage, but {edition} Edition cannot license it:"
        " an Enterprise Edition option in use outside Enterprise Edition"
        " is a compliance conversation, not a checkbox"
        for o in options
        if edition in ("Standard", "Standard 2", "Standard One")
        and o.note == "Enterprise Edition option"
        and o.currently_used
    )

    return LicenseExposure(
        True,
        banner,
        edition,
        cpu_count,
        cpu_cores,
        processor,
        tuple(options),
        conflicts,
    )
