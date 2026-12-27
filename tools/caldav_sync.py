#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright 2026 Joshua Warren
"""caldav_sync: two-way Calendar sync between a vdir of .ics files and a CalDAV collection.

A caldav_sync profile is a connection to one CalDAV calendar collection
(URL, optional username/password) plus a local vdir: a directory holding one
.ics file per event, the same layout vdirsyncer's filesystem storage uses.
Three profile sources are read, never written:

  vdirsyncer  ~/.config/vdirsyncer/config  [storage X] type=caldav +
              [storage Y] type=filesystem + [pair P] a/b/collections.
              Explicit collections map to url+<collection> / path/<collection>;
              "from a" / "from b" profiles are marked discover=True and are
              expanded with CalDAV calendar discovery at sync time.
  thunderbird ~/.thunderbird/profiles.ini -> <profile>/prefs.js
              calendar.registry.<id>.{type,uri,name,username}
  evolution   ~/.config/evolution/sources/*.source  [Calendar] BackendName=caldav
              [Authentication] Host/Port/User/Protocol + [CalDAV] RelativeUri

CalDAV is spoken over plain HTTP with the standard library: PROPFIND discovery
(current-user-principal -> calendar-home-set -> calendar collections),
REPORT calendar-query for the item/etag listing (PROPFIND Depth: 1 fallback
when REPORT is refused), GET, PUT and DELETE. Updates and deletes carry an
If-Match ETag and new items If-None-Match: *, so a concurrent change on the
server returns 412 PreconditionFailed instead of being overwritten.

Two-way sync keeps a state file (.caldav-sync-state.json in the vdir) mapping
href -> {etag, file, sha256}. A change on one side is propagated to the other:
local edits push with If-Match, remote edits pull and overwrite an unmodified
local file, deletions propagate both ways. When both sides changed (or an
untracked local file collides with a remote item) the policy decides the
winner: newer (default: later LAST-MODIFIED/DTSTAMP, ties to remote), local,
or remote; a losing local edit is kept under .conflicts/<timestamp>-<name>.ics
so nothing is lost. --dry-run prints the plan without writing anything.

CLI verbs (all take --url/--username/--password or --profile NAME):
  profiles              list profiles found on this machine
  calendars             list calendar collections on a server
  list                  list items (href + etag) in a collection
  get HREF              print one event's .ics
  create ...            PUT a new event (If-None-Match: *)
  update HREF ...       modify a field on a server event (If-Match)
  delete HREF           DELETE a server event (If-Match)
  sync                  run one two-way sync pass (--dry-run/--conflict/--discover)
"""

import argparse
import ast
import base64
import configparser
import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET

DAV = "DAV:"
CALDAV = "urn:ietf:params:xml:ns:caldav"
STATE_NAME = ".caldav-sync-state.json"
CONFLICTS_DIR = ".conflicts"
USER_AGENT = "caldav_sync/1.0 (omarchy-ane)"


class CalDAVError(Exception):
    """Transport or protocol failure talking to a CalDAV server."""


class AuthError(CalDAVError):
    """The server answered 401 Unauthorized."""


class NotFound(CalDAVError):
    """The requested item or collection does not exist."""


class PreconditionFailed(CalDAVError):
    """An If-Match / If-None-Match guard refused the write (HTTP 412)."""


class ICSError(ValueError):
    """The text is not a VCALENDAR with a VEVENT."""


class ProfileError(ValueError):
    """A profile source cannot be read."""


# --------------------------------------------------------------------------
# iCalendar (RFC 5545) - the VEVENT subset the sync needs
# --------------------------------------------------------------------------

def unfold(text):
    """Split .ics text into logical (unfolded) lines; CRLF/LF/CR all end a line."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    out = []
    for line in text.split("\n"):
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def fold(line, limit=75):
    """Fold one logical line at `limit` UTF-8 octets (never splits a sequence)."""
    raw = line.encode("utf-8")
    if len(raw) <= limit:
        return [line]
    parts = []
    cur = b""
    for ch in line:
        enc = ch.encode("utf-8")
        if len(cur) + len(enc) > limit:
            parts.append(cur.decode("utf-8"))
            cur = b" " + enc
        else:
            cur += enc
    if cur:
        parts.append(cur.decode("utf-8"))
    return parts


def escape_text(value):
    """Escape a TEXT property value: backslash, comma, semicolon, newline."""
    return (value.replace("\\", "\\\\").replace(";", "\\;")
            .replace(",", "\\,").replace("\n", "\\n"))


def unescape_text(value):
    out = []
    i = 0
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            out.append("\n" if nxt in "nN" else nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def split_property(line):
    """Parse 'NAME;P=VAL:value' -> (NAME, {param: value}, value)."""
    # the first ':' outside a quoted parameter value ends the name/params part
    in_quote = False
    colon = -1
    for i, ch in enumerate(line):
        if ch == '"':
            in_quote = not in_quote
        elif ch == ":" and not in_quote:
            colon = i
            break
    if colon < 0:
        return line.strip().upper(), {}, ""
    head, value = line[:colon], line[colon + 1:]
    chunks = []
    cur = []
    in_quote = False
    for ch in head:
        if ch == '"':
            in_quote = not in_quote
            cur.append(ch)
        elif ch == ";" and not in_quote:
            chunks.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    chunks.append("".join(cur))
    name = chunks[0].strip().upper()
    params = {}
    for chunk in chunks[1:]:
        if "=" in chunk:
            k, v = chunk.split("=", 1)
            params[k.strip().upper()] = v.strip().strip('"')
    return name, params, value


def parse_ical_datetime(value):
    """Parse an iCalendar DATE/DATE-TIME (or ISO 8601) into an aware UTC datetime."""
    s = value.strip()
    if not s:
        return None
    for fmt in ("%Y%m%dT%H%M%SZ", "%Y%m%dT%H%M%S", "%Y%m%dT%H%MZ",
                "%Y%m%dT%H%M", "%Y%m%d"):
        try:
            parsed = dt.datetime.strptime(s, fmt)
            return parsed.replace(tzinfo=dt.timezone.utc)
        except ValueError:
            continue
    try:
        parsed = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def format_ical_datetime(value):
    """Render a datetime (or parseable string) as a UTC iCalendar DATE-TIME."""
    if isinstance(value, dt.datetime):
        parsed = value
    else:
        parsed = parse_ical_datetime(str(value))
    if parsed is None:
        raise ICSError("not a date/time: %r" % (value,))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


class VEvent:
    """One VEVENT inside a VCALENDAR, with unknown properties kept for round-trip."""

    def __init__(self, uid="", summary="", dtstart="", dtend="", description="",
                 location="", dtstamp="", last_modified="", sequence="",
                 status="", extra=(), raw=""):
        self.uid = uid
        self.summary = summary
        self.dtstart = dtstart
        self.dtend = dtend
        self.description = description
        self.location = location
        self.dtstamp = dtstamp
        self.last_modified = last_modified
        self.sequence = sequence
        self.status = status
        self.extra = list(extra)
        self.raw = raw

    @property
    def stamp(self):
        """When the event was last touched: LAST-MODIFIED, else DTSTAMP, else None."""
        for value in (self.last_modified, self.dtstamp):
            parsed = parse_ical_datetime(value)
            if parsed is not None:
                return parsed
        return None

    def to_ical(self, prodid="-//omarchy-ane//caldav_sync//EN"):
        """Render a complete VCALENDAR text with CRLF line endings."""
        lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:" + prodid,
                 "BEGIN:VEVENT",
                 "UID:" + (self.uid or ""),
                 "DTSTAMP:" + (self.dtstamp or format_ical_datetime(dt.datetime.now(dt.timezone.utc)))]
        if self.dtstart:
            lines.append("DTSTART:" + self.dtstart)
        if self.dtend:
            lines.append("DTEND:" + self.dtend)
        if self.summary:
            lines.append("SUMMARY:" + escape_text(self.summary))
        if self.description:
            lines.append("DESCRIPTION:" + escape_text(self.description))
        if self.location:
            lines.append("LOCATION:" + escape_text(self.location))
        if self.last_modified:
            lines.append("LAST-MODIFIED:" + self.last_modified)
        if self.sequence:
            lines.append("SEQUENCE:" + str(self.sequence))
        if self.status:
            lines.append("STATUS:" + self.status)
        lines.extend(self.extra)
        lines.extend(["END:VEVENT", "END:VCALENDAR"])
        out = []
        for line in lines:
            out.extend(fold(line))
        return "\r\n".join(out) + "\r\n"


def _find_vevent(lines):
    """Return (start, end) line indices of the first VEVENT block."""
    start = None
    depth = 0
    for i, line in enumerate(lines):
        up = line.strip().upper()
        if up == "BEGIN:VEVENT" and start is None:
            start = i
            depth = 1
            continue
        if start is None:
            continue
        if up.startswith("BEGIN:"):
            depth += 1
        elif up.startswith("END:"):
            depth -= 1
            if depth == 0:
                return start, i
    return None


def parse_event(text):
    """Parse the first VEVENT out of a VCALENDAR text into a VEvent."""
    if not isinstance(text, str) or "BEGIN:VEVENT" not in text.upper():
        raise ICSError("no VEVENT in text")
    lines = unfold(text)
    span = _find_vevent(lines)
    if span is None:
        raise ICSError("unterminated VEVENT")
    start, end = span
    ev = VEvent(raw=text)
    depth = 0
    for line in lines[start + 1:end]:
        up = line.strip().upper()
        if up.startswith("BEGIN:"):
            depth += 1
            ev.extra.append(line)
            continue
        if up.startswith("END:"):
            depth -= 1
            ev.extra.append(line)
            continue
        if depth > 0:  # nested component (VALARM, ...) kept verbatim
            ev.extra.append(line)
            continue
        name, _params, value = split_property(line)
        if not name:
            continue
        if name == "UID":
            ev.uid = value.strip()
        elif name == "SUMMARY":
            ev.summary = unescape_text(value)
        elif name == "DTSTART":
            ev.dtstart = value.strip()
        elif name == "DTEND":
            ev.dtend = value.strip()
        elif name == "DESCRIPTION":
            ev.description = unescape_text(value)
        elif name == "LOCATION":
            ev.location = unescape_text(value)
        elif name == "DTSTAMP":
            ev.dtstamp = value.strip()
        elif name == "LAST-MODIFIED":
            ev.last_modified = value.strip()
        elif name == "SEQUENCE":
            ev.sequence = value.strip()
        elif name == "STATUS":
            ev.status = value.strip()
        else:
            ev.extra.append(line)
    return ev


def event_uid(text):
    """The UID of the first VEVENT, or None when the text has none."""
    try:
        uid = parse_event(text).uid
    except ICSError:
        return None
    return uid or None


def event_stamp(text):
    """LAST-MODIFIED/DTSTAMP of the first VEVENT, or None."""
    try:
        return parse_event(text).stamp
    except ICSError:
        return None


def looks_like_ics(text):
    """True when text has a BEGIN:VCALENDAR with a BEGIN:VEVENT."""
    head = text[:4096].upper()
    return "BEGIN:VCALENDAR" in head and "BEGIN:VEVENT" in text.upper()


def build_event(uid=None, summary="", start=None, end=None, description="",
                location="", dtstamp=None, sequence=0, status=""):
    """Build a VCALENDAR text for one new VEVENT."""
    now = dt.datetime.now(dt.timezone.utc)
    ev = VEvent(
        uid=uid or (uuid.uuid4().hex + "@caldav-sync"),
        summary=summary,
        dtstart=format_ical_datetime(start) if start else "",
        dtend=format_ical_datetime(end) if end else "",
        description=description,
        location=location,
        dtstamp=format_ical_datetime(dtstamp or now),
        last_modified=format_ical_datetime(dtstamp or now),
        sequence=str(sequence) if sequence else "",
        status=status,
    )
    return ev.to_ical()


# --------------------------------------------------------------------------
# vdir: one .ics file per event
# --------------------------------------------------------------------------

class Vdir:
    """A directory of .ics files, the local side of the sync."""

    def __init__(self, path):
        self.path = pathlib.Path(os.path.expanduser(str(path)))

    def ensure(self):
        self.path.mkdir(parents=True, exist_ok=True)

    def names(self):
        """Sorted .ics file names directly inside the directory (dotfiles skipped)."""
        if not self.path.is_dir():
            return []
        return sorted(p.name for p in self.path.iterdir()
                      if p.is_file() and not p.name.startswith(".")
                      and p.suffix.lower() == ".ics")

    def read(self, name):
        """Read one .ics file byte-exact (no newline translation: hashes must match)."""
        return (self.path / name).read_bytes().decode("utf-8", "replace")

    def read_all(self):
        return {name: self.read(name) for name in self.names()}

    def write(self, name, text):
        """Write atomically: a temp file in the same directory, then os.replace."""
        self.ensure()
        target = self.path / name
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(self.path))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
            os.replace(tmp, target)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return target

    def delete(self, name):
        try:
            (self.path / name).unlink()
            return True
        except FileNotFoundError:
            return False

    def save_conflict(self, name, text):
        """Keep a losing local edit under .conflicts/<timestamp>-<name>."""
        dest = self.path / CONFLICTS_DIR
        dest.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        target = dest / ("%s-%s" % (stamp, name))
        target.write_text(text, encoding="utf-8")
        return target


def filename_for(href):
    """The local .ics file name for a server href (percent-decoded basename)."""
    base = urllib.parse.unquote(href.rstrip("/").rsplit("/", 1)[-1])
    base = base.replace("/", "_").replace("\\", "_").replace("\x00", "")
    if base in ("", ".", "..") or base.startswith("."):
        base = "event-" + hashlib.sha256(href.encode("utf-8")).hexdigest()[:12] + ".ics"
    if not base.lower().endswith(".ics"):
        base += ".ics"
    return base


# --------------------------------------------------------------------------
# Profiles: vdirsyncer, Thunderbird, Evolution
# --------------------------------------------------------------------------

class Profile:
    """One calendar connection: server collection URL, credentials, local vdir."""

    def __init__(self, name, kind, url, username="", password="", vdir="",
                 collections=(), discover=False, password_fetch=None):
        self.name = name
        self.kind = kind
        self.url = url
        self.username = username
        self.password = password
        self.vdir = vdir
        self.collections = tuple(collections)
        self.discover = discover
        self.password_fetch = tuple(password_fetch) if password_fetch else None

    def as_dict(self):
        return {"name": self.name, "kind": self.kind, "url": self.url,
                "username": self.username, "vdir": self.vdir,
                "collections": list(self.collections), "discover": self.discover}

    def __repr__(self):
        return ("Profile(name=%r, kind=%r, url=%r, username=%r, vdir=%r, discover=%r)"
                % (self.name, self.kind, self.url, self.username, self.vdir, self.discover))

    def resolved_password(self):
        """The profile password, running a vdirsyncer password.fetch command if needed."""
        if self.password:
            return self.password
        if self.password_fetch:
            cmd = list(self.password_fetch)
            if cmd and cmd[0] == "command":
                cmd = cmd[1:]
            if cmd:
                try:
                    done = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise CalDAVError("password.fetch failed: %s" % exc)
                if done.returncode != 0:
                    raise CalDAVError("password.fetch exited %d" % done.returncode)
                return done.stdout.rstrip("\n")
        return ""


def _vdirsyncer_value(raw):
    """vdirsyncer values are Python-ish literals: 'x', ["a"], true, 5."""
    raw = raw.strip()
    if not raw:
        return ""
    low = raw.lower()
    if low in ("true", "false"):
        return low == "true"
    try:
        return ast.literal_eval(raw)
    except (ValueError, SyntaxError):
        return raw.strip("\"'")


def _parse_vdirsyncer_sections(text):
    sections = []
    current = None
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = re.match(r"^\[(\w+)(?:\s+(.+))?\]\s*$", stripped)
        if match:
            kind = match.group(1).lower()
            inst = (match.group(2) or "").strip()
            current = {"kind": kind, "name": inst, "values": {}, "line": lineno}
            sections.append(current)
            continue
        if current is None:
            continue
        if "=" not in stripped:
            raise ProfileError("vdirsyncer config line %d: no '='" % lineno)
        key, value = stripped.split("=", 1)
        current["values"][key.strip().lower()] = _vdirsyncer_value(value)
    return sections


def parse_vdirsyncer_config(text, home=None):
    """Parse a vdirsyncer config into CalDAV Profiles (one per pair collection)."""
    sections = _parse_vdirsyncer_sections(text)
    storages = {s["name"]: s for s in sections if s["kind"] == "storage"}
    pairs = [s for s in sections if s["kind"] == "pair"]
    profiles = []

    def _creds(storage):
        vals = storage["values"]
        user = vals.get("username") or ""
        password = vals.get("password") or ""
        fetch = vals.get("password.fetch")
        if isinstance(fetch, str):
            fetch = shlex.split(fetch)
        if not isinstance(fetch, (list, tuple)):
            fetch = None
        return str(user), str(password), fetch

    def _is_caldav(storage):
        return str(storage["values"].get("type", "")).lower() == "caldav"

    def _is_filesystem(storage):
        return str(storage["values"].get("type", "")).lower() == "filesystem"

    def _expand_dir(value):
        return os.path.normpath(os.path.expanduser(str(value))) if value else ""

    for pair in pairs:
        vals = pair["values"]
        a = storages.get(str(vals.get("a", "")))
        b = storages.get(str(vals.get("b", "")))
        if not a or not b:
            continue
        caldav = a if _is_caldav(a) else (b if _is_caldav(b) else None)
        filesystem = a if _is_filesystem(a) else (b if _is_filesystem(b) else None)
        if not caldav or not filesystem:
            continue
        user, password, fetch = _creds(caldav)
        base_url = str(caldav["values"].get("url", "")).rstrip("/") + "/"
        base_vdir = _expand_dir(filesystem["values"].get("path", ""))
        collections = vals.get("collections", "")
        if isinstance(collections, str):
            collections = [collections] if collections else []
        elif not isinstance(collections, (list, tuple)):
            collections = []
        explicit = []
        discover = False
        for item in collections:
            item = str(item)
            if item.lower().startswith("from "):
                discover = True
            elif item:
                explicit.append(item)
        if discover or not explicit:
            profiles.append(Profile(
                name=pair["name"], kind="vdirsyncer", url=base_url,
                username=user, password=password, vdir=base_vdir,
                discover=discover, password_fetch=fetch))
        for collection in explicit:
            profiles.append(Profile(
                name="%s/%s" % (pair["name"], collection), kind="vdirsyncer",
                url=urllib.parse.urljoin(base_url, collection + "/"),
                username=user, password=password,
                vdir=os.path.join(base_vdir, collection) if base_vdir else "",
                collections=(collection,), password_fetch=fetch))

    if not pairs:
        for storage in storages.values():
            if not _is_caldav(storage):
                continue
            user, password, fetch = _creds(storage)
            profiles.append(Profile(
                name=storage["name"], kind="vdirsyncer",
                url=str(storage["values"].get("url", "")).rstrip("/") + "/",
                username=user, password=password, password_fetch=fetch))
    return profiles


def _thunderbird_prefs(text):
    """Extract {key: value} from a Thunderbird prefs.js (user_pref lines only)."""
    prefs = {}
    pattern = re.compile(r'^\s*user_pref\(\s*("(?:[^"\\]|\\.)*")\s*,\s*(.*?)\s*\)\s*;\s*$')
    for line in text.splitlines():
        match = pattern.match(line)
        if not match:
            continue
        try:
            key = json.loads(match.group(1))
        except ValueError:
            continue
        raw = match.group(2)
        try:
            value = json.loads(raw)
        except ValueError:
            value = raw.strip("\"'")
        prefs[key] = value
    return prefs


def _thunderbird_profile_dirs(thunderbird_dir):
    """Profile directory paths from profiles.ini, else *.default* subdirectories."""
    root = pathlib.Path(thunderbird_dir)
    ini = root / "profiles.ini"
    dirs = []
    if ini.is_file():
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(ini.read_text(encoding="utf-8", errors="replace"))
        for section in parser.sections():
            if not section.lower().startswith("profile"):
                continue
            path = parser[section].get("Path") or parser[section].get("path")
            if not path:
                continue
            relative = parser[section].get("IsRelative", "1")
            candidate = root / path if str(relative).strip() != "0" else pathlib.Path(path)
            dirs.append(candidate)
    if not dirs and root.is_dir():
        dirs = sorted(p for p in root.iterdir() if p.is_dir() and ".default" in p.name)
    return dirs


def _data_home(home):
    if home is None:
        return pathlib.Path(os.environ.get("XDG_DATA_HOME") or
                            os.path.expanduser("~/.local/share"))
    return pathlib.Path(home) / ".local" / "share"


def thunderbird_profiles(home=None):
    """CalDAV Profile entries from Thunderbird profile prefs.js files."""
    base = pathlib.Path(home) if home else pathlib.Path.home()
    thunderbird_dir = base / ".thunderbird"
    if not thunderbird_dir.is_dir():
        alt = base / ".mozilla-thunderbird"
        if alt.is_dir():
            thunderbird_dir = alt
    profiles = []
    for prof_dir in _thunderbird_profile_dirs(thunderbird_dir):
        prefs_file = prof_dir / "prefs.js"
        if not prefs_file.is_file():
            prefs_file = prof_dir / "user.js"
        if not prefs_file.is_file():
            continue
        prefs = _thunderbird_prefs(prefs_file.read_text(encoding="utf-8", errors="replace"))
        cal_ids = set()
        for key, value in prefs.items():
            match = re.match(r"^calendar\.registry\.([^.]+)\.type$", key)
            if match and str(value).lower() == "caldav":
                cal_ids.add(match.group(1))
        for cal_id in sorted(cal_ids):
            prefix = "calendar.registry.%s." % cal_id
            url = str(prefs.get(prefix + "uri", ""))
            if not url:
                continue
            name = str(prefs.get(prefix + "name") or prefs.get(prefix + "calendar-name")
                       or cal_id)
            username = str(prefs.get(prefix + "username", "") or "")
            password = str(prefs.get(prefix + "password", "") or "")
            vdir = _data_home(home) / "caldav-sync" / "thunderbird" / cal_id
            profiles.append(Profile(name="thunderbird:%s" % name, kind="thunderbird",
                                    url=url, username=username, password=password,
                                    vdir=str(vdir)))
    return profiles


def _gkfile_get(parser, section, key, default=""):
    if not parser.has_section(section):
        return default
    for k, v in parser[section].items():
        if k.lower() == key.lower():
            return v
    return default


def evolution_profiles(home=None):
    """CalDAV Profile entries from Evolution .source data source files."""
    base = pathlib.Path(home) if home else pathlib.Path.home()
    sources_dir = base / ".config" / "evolution" / "sources"
    if not sources_dir.is_dir():
        return []
    profiles = []
    for source in sorted(sources_dir.glob("*.source")):
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        parser.optionxform = str
        try:
            parser.read_string(source.read_text(encoding="utf-8", errors="replace"))
        except configparser.Error:
            continue
        backend = (_gkfile_get(parser, "Calendar", "BackendName")
                   or _gkfile_get(parser, "CalDAV", "BackendName"))
        relative = _gkfile_get(parser, "CalDAV", "RelativeUri")
        host = _gkfile_get(parser, "Authentication", "Host")
        if backend.lower() != "caldav" and not relative:
            continue
        if not host:
            continue
        protocol = (_gkfile_get(parser, "Authentication", "Protocol") or "https").lower()
        port = _gkfile_get(parser, "Authentication", "Port")
        secure = _gkfile_get(parser, "Security", "Secure", "true").lower()
        if protocol not in ("http", "https"):
            protocol = "https" if secure not in ("false", "0") else "http"
        netloc = host
        if port and port not in (("443" if protocol == "https" else "80"),):
            netloc = "%s:%s" % (host, port)
        path = relative if relative.startswith("/") else "/" + relative if relative else "/"
        url = "%s://%s%s" % (protocol, netloc, path)
        display = _gkfile_get(parser, "Data Source", "DisplayName") or source.stem
        username = _gkfile_get(parser, "Authentication", "User")
        vdir = _data_home(home) / "caldav-sync" / "evolution" / source.stem
        profiles.append(Profile(name="evolution:%s" % display, kind="evolution",
                                url=url, username=username, vdir=str(vdir)))
    return profiles


def vdirsyncer_profiles(home=None):
    """CalDAV Profile entries from ~/.config/vdirsyncer/config, if present."""
    base = pathlib.Path(home) if home else pathlib.Path.home()
    config = base / ".config" / "vdirsyncer" / "config"
    if not config.is_file():
        return []
    try:
        text = config.read_text(encoding="utf-8", errors="replace")
        return parse_vdirsyncer_config(text, home=home)
    except ProfileError:
        raise


def all_profiles(home=None):
    """Every profile from all three sources, in vdirsyncer/Thunderbird/Evolution order."""
    profiles = list(vdirsyncer_profiles(home))
    profiles.extend(thunderbird_profiles(home))
    profiles.extend(evolution_profiles(home))
    return profiles


def find_profile(name, home=None, profiles=None):
    """Match a profile by name; accepts 'kind:name' to disambiguate."""
    candidates = profiles if profiles is not None else all_profiles(home)
    exact = [p for p in candidates if p.name == name]
    if len(exact) == 1:
        return exact[0]
    if ":" in name:
        kind, rest = name.split(":", 1)
        matches = [p for p in candidates if p.kind == kind and p.name.split(":", 1)[-1] == rest]
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise ProfileError("profile %r is ambiguous (%d matches)" % (name, len(matches)))
    if len(exact) > 1:
        raise ProfileError("profile %r is ambiguous (%d matches)" % (name, len(exact)))
    raise ProfileError("no profile named %r; found: %s"
                       % (name, ", ".join(p.name for p in candidates) or "(none)"))


# --------------------------------------------------------------------------
# CalDAV over HTTP (stdlib only)
# --------------------------------------------------------------------------

CALENDAR_QUERY = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<C:calendar-query xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
    '<D:prop><D:getetag/></D:prop>'
    '<C:filter><C:comp-filter name="VCALENDAR">'
    '<C:comp-filter name="VEVENT"/></C:comp-filter></C:filter>'
    '</C:calendar-query>'
)

PROPFIND_ETAG = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<D:propfind xmlns:D="DAV:"><D:prop><D:getetag/><D:resourcetype/></D:prop></D:propfind>'
)

PROPFIND_PRINCIPAL = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<D:propfind xmlns:D="DAV:"><D:prop><D:current-user-principal/>'
    '<D:resourcetype/></D:prop></D:propfind>'
)

PROPFIND_HOME = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<D:propfind xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
    '<D:prop><C:calendar-home-set/><D:resourcetype/></D:prop></D:propfind>'
)

PROPFIND_CALENDARS = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<D:propfind xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
    '<D:prop><D:resourcetype/><D:displayname/><D:getetag/><C:getctag/>'
    '<C:supported-calendar-component-set/></D:prop></D:propfind>'
)


class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body

    @property
    def text(self):
        return self.body.decode("utf-8", "replace")

    def header(self, name):
        lname = name.lower()
        for key, value in self.headers.items():
            if key.lower() == lname:
                return value
        return None

    @property
    def etag(self):
        return self.header("ETag")


def _local(tag, ns=DAV):
    return "{%s}%s" % (ns, tag)


def _parse_xml(xml_text):
    """Parse a server multistatus; malformed XML is a CalDAVError, not a traceback."""
    try:
        return ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise CalDAVError("malformed XML from the server: %s" % exc) from None


def parse_etag_list(xml_text):
    """href -> etag from a caldav calendar-query or propfind multistatus."""
    root = ET.fromstring(xml_text)
    out = {}
    for resp in root.iter(_local("response")):
        href = resp.findtext(_local("href"))
        if href is None:
            continue
        href = href.strip()
        for propstat in resp.findall(_local("propstat")):
            status = propstat.findtext(_local("status"), "")
            if "200" not in status:
                continue
            etag = propstat.findtext(".//" + _local("getetag"))
            if etag is None:
                continue
            out[href] = etag.strip()
    return out


def parse_current_user_principal(xml_text):
    root = _parse_xml(xml_text)
    href = root.findtext(".//" + _local("current-user-principal") + "/" + _local("href"))
    return href.strip() if href else None


def parse_calendar_home_set(xml_text):
    root = _parse_xml(xml_text)
    href = root.findtext(".//" + _local("calendar-home-set", CALDAV) + "/" + _local("href"))
    return href.strip() if href else None


def parse_calendars(xml_text):
    """Calendar collections in a propfind multistatus: [{href, displayname, ctag}]."""
    root = _parse_xml(xml_text)
    out = []
    for resp in root.iter(_local("response")):
        href = resp.findtext(_local("href"))
        if href is None:
            continue
        for propstat in resp.findall(_local("propstat")):
            status = propstat.findtext(_local("status"), "")
            if "200" not in status:
                continue
            prop = propstat.find(_local("prop"))
            if prop is None:
                continue
            rtype = prop.find(_local("resourcetype"))
            is_calendar = False
            if rtype is not None:
                is_calendar = rtype.find(_local("calendar", CALDAV)) is not None
            if not is_calendar:
                continue
            name = prop.findtext(_local("displayname")) or ""
            ctag = prop.findtext(_local("getctag", CALDAV)) or ""
            out.append({"href": href.strip(), "displayname": name.strip(),
                        "ctag": ctag.strip()})
    return out


class Calendar:
    def __init__(self, href, displayname="", ctag=""):
        self.href = href
        self.displayname = displayname
        self.ctag = ctag

    def as_dict(self):
        return {"href": self.href, "displayname": self.displayname, "ctag": self.ctag}

    def __repr__(self):
        return "Calendar(href=%r, displayname=%r)" % (self.href, self.displayname)


class CalDAVClient:
    """Minimal CalDAV client for one calendar collection URL (or a base URL to discover)."""

    def __init__(self, url, username="", password="", timeout=30):
        if not url:
            raise CalDAVError("no calendar URL")
        self.url = url if url.endswith("/") else url + "/"
        parsed = urllib.parse.urlsplit(self.url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise CalDAVError("not an http(s) URL: %r" % (url,))
        self.username = username or ""
        self.password = password or ""
        self.timeout = timeout
        self._auth = None
        if self.username or self.password:
            token = base64.b64encode(("%s:%s" % (self.username, self.password))
                                     .encode("utf-8")).decode("ascii")
            self._auth = "Basic " + token

    # -- transport ---------------------------------------------------------

    def request(self, method, url, body=None, headers=None):
        """Send one HTTP request; HTTP errors come back as a Response, 401 raises."""
        headers = dict(headers or {})
        headers.setdefault("User-Agent", USER_AGENT)
        if self._auth:
            headers.setdefault("Authorization", self._auth)
        data = None
        if body is not None:
            data = body.encode("utf-8") if isinstance(body, str) else body
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                payload = resp.read()
                return Response(resp.status, dict(resp.headers.items()), payload)
        except urllib.error.HTTPError as exc:
            payload = exc.read() if exc.fp is not None else b""
            response = Response(exc.code, dict(exc.headers.items()), payload)
            if exc.code == 401:
                raise AuthError("401 Unauthorized for %s (username %r)" %
                                (url, self.username)) from None
            return response
        except (urllib.error.URLError, OSError) as exc:
            raise CalDAVError("cannot reach %s: %s" % (url, exc)) from None

    def resolve(self, href):
        """Turn a server href (absolute path or absolute URL) into a full URL."""
        return urllib.parse.urljoin(self.url, href)

    @staticmethod
    def normalize_href(href):
        """The path form of an href: what state keys and server listings share."""
        parsed = urllib.parse.urlsplit(href)
        if parsed.scheme or parsed.netloc:
            return parsed.path or "/"
        return href

    def item_href(self, filename):
        """The path-form href of an item resource named `filename` in this collection."""
        return self.collection_path.rstrip("/") + "/" + urllib.parse.quote(filename, safe="")

    def item_url(self, filename):
        """The URL of an item resource named `filename` in this collection."""
        return self.resolve(self.item_href(filename))

    @property
    def collection_path(self):
        return urllib.parse.urlsplit(self.url).path

    # -- discovery ---------------------------------------------------------

    def discover_calendars(self):
        """List calendar collections under this URL (principal -> home -> depth 1)."""
        # a URL that is itself a calendar answers a depth-0 propfind
        resp = self.request("PROPFIND", self.url, PROPFIND_CALENDARS,
                            {"Depth": "0", "Content-Type": "application/xml; charset=utf-8"})
        if resp.status in (200, 207):
            found = [Calendar(c["href"], c["displayname"], c["ctag"])
                     for c in parse_calendars(resp.text)]
            if found:
                return found
        elif resp.status not in (200, 207, 403, 404, 405, 501):
            raise CalDAVError("PROPFIND %s -> HTTP %d" % (self.url, resp.status))

        # a URL that is a calendar home answers a depth-1 propfind
        resp = self.request("PROPFIND", self.url, PROPFIND_CALENDARS,
                            {"Depth": "1", "Content-Type": "application/xml; charset=utf-8"})
        if resp.status in (200, 207):
            found = [Calendar(c["href"], c["displayname"], c["ctag"])
                     for c in parse_calendars(resp.text)]
            if found:
                return found

        # otherwise walk current-user-principal -> calendar-home-set
        resp = self.request("PROPFIND", self.url, PROPFIND_PRINCIPAL,
                            {"Depth": "0", "Content-Type": "application/xml; charset=utf-8"})
        principal = None
        if resp.status in (200, 207):
            principal = parse_current_user_principal(resp.text)
        home = None
        if principal:
            presp = self.request("PROPFIND", self.resolve(principal), PROPFIND_HOME,
                                 {"Depth": "0", "Content-Type": "application/xml; charset=utf-8"})
            if presp.status in (200, 207):
                home = parse_calendar_home_set(presp.text)
        home_url = self.resolve(home) if home else self.url
        cresp = self.request("PROPFIND", home_url, PROPFIND_CALENDARS,
                             {"Depth": "1", "Content-Type": "application/xml; charset=utf-8"})
        if cresp.status not in (200, 207):
            raise CalDAVError("PROPFIND %s -> HTTP %d" % (home_url, cresp.status))
        return [Calendar(c["href"], c["displayname"], c["ctag"])
                for c in parse_calendars(cresp.text)]

    def ensure_calendar(self):
        """Create this collection (and missing parent collections) if it is absent."""
        probe = self.request("PROPFIND", self.url, PROPFIND_CALENDARS,
                             {"Depth": "0", "Content-Type": "application/xml; charset=utf-8"})
        if probe.status in (200, 207) and parse_calendars(probe.text):
            return False
        if self.collection_path != "/":
            parts = [p for p in self.collection_path.split("/") if p]
            base = "%s://%s" % (urllib.parse.urlsplit(self.url).scheme,
                                urllib.parse.urlsplit(self.url).netloc)
            path = ""
            for part in parts[:-1]:
                path += "/" + part
                resp = self.request("MKCOL", base + path + "/")
                if resp.status not in (200, 201, 204, 301, 405) and resp.status != 409:
                    raise CalDAVError("MKCOL %s -> HTTP %d" % (base + path, resp.status))
            # a 409 above means a parent still missing; Radicale needs them one by one
        resp = self.request("MKCALENDAR", self.url)
        if resp.status not in (200, 201, 204, 405):
            raise CalDAVError("MKCALENDAR %s -> HTTP %d" % (self.url, resp.status))
        return True

    # -- item listing / reads ---------------------------------------------

    def items(self):
        """href -> etag for every event in this collection."""
        resp = self.request("REPORT", self.url, CALENDAR_QUERY,
                            {"Depth": "1", "Content-Type": "application/xml; charset=utf-8"})
        if resp.status not in (200, 207):
            resp = self.request("PROPFIND", self.url, PROPFIND_ETAG,
                                {"Depth": "1", "Content-Type": "application/xml; charset=utf-8"})
            if resp.status not in (200, 207):
                raise CalDAVError("listing %s failed: REPORT HTTP %d"
                                  % (self.url, resp.status))
        listing = parse_etag_list(resp.text)
        collection = urllib.parse.unquote(self.collection_path)
        out = {}
        for href, etag in listing.items():
            href = self.normalize_href(href)
            if href.endswith("/"):
                continue  # the collection itself, not an item
            if urllib.parse.unquote(href) == collection:
                continue
            out[href] = etag
        return out

    def get_event(self, href):
        """Return (ics_text, etag) for one item; raises NotFound on 404."""
        resp = self.request("GET", self.resolve(href))
        if resp.status == 404:
            raise NotFound("no item at %s" % href)
        if resp.status not in (200, 203):
            raise CalDAVError("GET %s -> HTTP %d" % (href, resp.status))
        return resp.text, (resp.etag or self.etag_of(href))

    def etag_of(self, href):
        """The current ETag of one item (PROPFIND Depth 0, then GET headers)."""
        resp = self.request("PROPFIND", self.resolve(href), PROPFIND_ETAG,
                            {"Depth": "0", "Content-Type": "application/xml; charset=utf-8"})
        if resp.status in (200, 207):
            found = parse_etag_list(resp.text)
            for value in found.values():
                return value
        resp = self.request("GET", self.resolve(href))
        if resp.status not in (200, 203):
            raise CalDAVError("cannot read etag for %s: HTTP %d" % (href, resp.status))
        return resp.etag or ""

    # -- writes ------------------------------------------------------------

    def put_event(self, href, text, etag=None, create_only=False):
        """PUT an item; returns (status, etag). 412 raises PreconditionFailed."""
        headers = {"Content-Type": "text/calendar; charset=utf-8"}
        if create_only:
            headers["If-None-Match"] = "*"
        elif etag:
            headers["If-Match"] = etag
        resp = self.request("PUT", self.resolve(href), text, headers)
        if resp.status == 412:
            raise PreconditionFailed("PUT %s refused: the item changed on the server" % href)
        if resp.status not in (200, 201, 204):
            if resp.status == 409:
                raise CalDAVError("PUT %s -> HTTP 409: parent collection missing" % href)
            raise CalDAVError("PUT %s -> HTTP %d" % (href, resp.status))
        new_etag = resp.etag
        if not new_etag:
            new_etag = self.etag_of(href)
        return resp.status, new_etag

    def create_event(self, text, uid=None, filename=None):
        """Create a new item (If-None-Match: *); returns (href, etag)."""
        if filename is None:
            ident = uid or event_uid(text) or uuid.uuid4().hex
            filename = ident if ident.lower().endswith(".ics") else ident + ".ics"
        href = self.item_href(filename)
        _, etag = self.put_event(href, text, create_only=True)
        return href, etag

    def update_event(self, href, text, etag=None):
        """Replace an item (If-Match when etag given); returns new etag."""
        _, new_etag = self.put_event(href, text, etag=etag)
        return new_etag

    def delete_event(self, href, etag=None):
        """Delete an item (If-Match when etag given); True when deleted, False if absent."""
        headers = {}
        if etag:
            headers["If-Match"] = etag
        resp = self.request("DELETE", self.resolve(href), headers=headers)
        if resp.status == 412:
            raise PreconditionFailed("DELETE %s refused: the item changed on the server" % href)
        if resp.status == 404:
            return False
        if resp.status not in (200, 202, 204):
            raise CalDAVError("DELETE %s -> HTTP %d" % (href, resp.status))
        return True


# --------------------------------------------------------------------------
# Two-way sync
# --------------------------------------------------------------------------

class SyncStateError(Exception):
    """The sync state file cannot be read."""


def load_state(vdir, name=STATE_NAME):
    path = vdir.path / name
    if not path.is_file():
        return {"version": 1, "collection": None, "items": {}}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SyncStateError("cannot read sync state %s: %s" % (path, exc))
    if not isinstance(state, dict) or not isinstance(state.get("items", {}), dict):
        raise SyncStateError("sync state %s has an unexpected shape" % path)
    state.setdefault("version", 1)
    state.setdefault("items", {})
    return state


def save_state(vdir, state, name=STATE_NAME):
    """Write the state file atomically (temp file + os.replace)."""
    vdir.ensure()
    path = vdir.path / name
    payload = json.dumps(state, indent=2, sort_keys=True) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".state-", dir=str(vdir.path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def _sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _conflict_winner(policy, local_text, remote_text):
    """Which side wins a conflict: 'local' or 'remote'."""
    if policy == "local":
        return "local"
    if policy == "remote":
        return "remote"
    local_stamp = event_stamp(local_text) if local_text else None
    remote_stamp = event_stamp(remote_text) if remote_text else None
    if local_stamp and remote_stamp and local_stamp > remote_stamp:
        return "local"
    return "remote"


def _sync_new_report():
    return {"pushed_create": 0, "pushed_update": 0, "pushed_delete": 0,
            "pulled_create": 0, "pulled_update": 0, "pulled_delete": 0,
            "conflicts": 0, "unchanged": 0, "skipped": 0, "actions": []}


def sync_once(vdir_path, client, conflict="newer", dry_run=False, state_name=STATE_NAME):
    """Run one two-way sync pass between a vdir and a CalDAV collection.

    Returns a report dict: pushed_{create,update,delete}, pulled_{...}, conflicts,
    unchanged, skipped and the ordered actions list.
    """
    if conflict not in ("newer", "local", "remote"):
        raise ValueError("conflict policy must be newer, local or remote (got %r)" % conflict)
    vdir = Vdir(vdir_path)
    vdir.ensure()
    state = load_state(vdir, state_name)
    items = state["items"]
    report = _sync_new_report()
    collection_url = getattr(client, "url", None)
    if state.get("collection") and collection_url and state["collection"] != collection_url:
        raise SyncStateError(
            "vdir %s is bound to %s, not %s" % (vdir.path, state["collection"], collection_url))
    state["collection"] = collection_url

    remote = dict(client.items())
    local = vdir.read_all()
    local_hash = {name: _sha256(text) for name, text in local.items()}

    def act(kind, op, href=None, fname=None, **extra):
        entry = {"action": kind, "op": op, "href": href, "file": fname}
        entry.update(extra)
        report["actions"].append(entry)

    def conflict_copy(fname, text):
        if text is not None and not dry_run:
            vdir.save_conflict(fname, text)

    def pull(href, fname, op):
        text, etag = client.get_event(href)
        if not dry_run:
            vdir.write(fname, text)
            local[fname] = text
            local_hash[fname] = _sha256(text)
            items[href] = {"etag": etag, "file": fname, "hash": _sha256(text)}
        report["pulled_" + op] += 1
        act("pull", op, href, fname)

    def push_create(href, fname, text):
        if not dry_run:
            _, etag = client.put_event(href, text, create_only=True)
            items[href] = {"etag": etag, "file": fname, "hash": _sha256(text)}
        report["pushed_create"] += 1
        act("push", "create", href, fname)

    def push_update(href, fname, text, etag):
        if not dry_run:
            _, new_etag = client.put_event(href, text, etag=etag)
            items[href] = {"etag": new_etag, "file": fname, "hash": _sha256(text)}
        report["pushed_update"] += 1
        act("push", "update", href, fname)

    def push_delete(href, fname, etag):
        if not dry_run:
            client.delete_event(href, etag)
            items.pop(href, None)
        report["pushed_delete"] += 1
        act("push", "delete", href, fname)

    def resolve_both_changed(href, fname, etag, local_text, op):
        """Both sides differ: pick the winner by policy, keep the loser."""
        remote_text, current_etag = client.get_event(href)
        winner = _conflict_winner(conflict, local_text, remote_text)
        report["conflicts"] += 1
        if winner == "local":
            if not dry_run:
                try:
                    _, new_etag = client.put_event(href, local_text, etag=current_etag)
                    items[href] = {"etag": new_etag, "file": fname, "hash": _sha256(local_text)}
                except PreconditionFailed:
                    pull(href, fname, "update")
                    return
            report["pushed_" + op] += 1
            act("push", op, href, fname, conflict="local-wins")
        else:
            conflict_copy(fname, local_text)
            pull(href, fname, op)
            act("conflict", "kept-local-copy", href, fname)

    # --- items known to the state or present on the server ---
    for href in sorted(set(remote) | set(items)):
        st = items.get(href)
        remote_etag = remote.get(href)
        fname = st["file"] if st else filename_for(href)
        local_text = local.get(fname)
        local_exists = local_text is not None
        if st is None:
            if remote_etag is None:
                continue
            if not local_exists:
                pull(href, fname, "create")
            elif looks_like_ics(local_text):
                resolve_both_changed(href, fname, remote_etag, local_text, "create")
            else:
                conflict_copy(fname, local_text)
                pull(href, fname, "create")
            continue

        if remote_etag is None:
            # gone from the server
            if not local_exists:
                items.pop(href, None)
                report["unchanged"] += 1
                continue
            local_changed = local_hash[fname] != st.get("hash")
            if not local_changed:
                if not dry_run:
                    vdir.delete(fname)
                    local.pop(fname, None)
                    local_hash.pop(fname, None)
                    items.pop(href, None)
                report["pulled_delete"] += 1
                act("pull", "delete", href, fname)
            elif conflict == "remote":
                conflict_copy(fname, local_text)
                if not dry_run:
                    vdir.delete(fname)
                    local.pop(fname, None)
                    local_hash.pop(fname, None)
                    items.pop(href, None)
                report["pulled_delete"] += 1
                report["conflicts"] += 1
                act("pull", "delete", href, fname, conflict="remote-wins")
            else:
                # local edit against a remote delete: keep the edit by re-creating
                report["conflicts"] += 1
                if not dry_run:
                    try:
                        _, new_etag = client.put_event(href, local_text, create_only=True)
                        items[href] = {"etag": new_etag, "file": fname,
                                       "hash": _sha256(local_text)}
                    except PreconditionFailed:
                        # somebody re-created it meanwhile; treat as remote changed
                        resolve_both_changed(href, fname, None, local_text, "update")
                        continue
                report["pushed_create"] += 1
                act("push", "create", href, fname, conflict="local-wins")
            continue

        remote_changed = st.get("etag") != remote_etag
        local_changed = local_exists and local_hash[fname] != st.get("hash")
        local_deleted = not local_exists

        if not remote_changed and not local_changed and not local_deleted:
            report["unchanged"] += 1
            continue

        if not remote_changed:
            if local_deleted:
                push_delete(href, fname, st.get("etag"))
            else:
                try:
                    push_update(href, fname, local_text, st.get("etag"))
                except PreconditionFailed:
                    resolve_both_changed(href, fname, st.get("etag"), local_text, "update")
            continue

        # remote changed
        if local_deleted:
            if conflict == "remote":
                pull(href, fname, "update")
            else:
                report["conflicts"] += 1
                push_delete(href, fname, remote_etag)
                act("conflict", "local-delete-wins", href, fname)
            continue
        if not local_changed:
            pull(href, fname, "update")
            continue
        resolve_both_changed(href, fname, remote_etag, local_text, "update")

    # --- local files the state does not know ---
    tracked = {st["file"] for st in items.values()}
    for fname in sorted(local):
        if fname in tracked:
            continue
        text = local[fname]
        if not looks_like_ics(text):
            report["skipped"] += 1
            act("skip", "not-ical", None, fname)
            continue
        if hasattr(client, "item_href"):
            href = client.item_href(fname)
        else:
            href = urllib.parse.urlsplit(client.item_url(fname)).path
        try:
            push_create(href, fname, text)
        except PreconditionFailed:
            # the server already has an item under this name
            resolve_both_changed(href, fname, None, text, "create")

    if not dry_run:
        save_state(vdir, state, state_name)
    return report


def expand_discovered(profile, client):
    """Expand a discover=True profile into one Profile per discovered calendar."""
    expanded = []
    for cal in client.discover_calendars():
        url = client.resolve(cal.href)
        ident = urllib.parse.unquote(cal.href.rstrip("/").rsplit("/", 1)[-1]) or "calendar"
        vdir = os.path.join(profile.vdir, ident) if profile.vdir else ""
        expanded.append(Profile(
            name="%s/%s" % (profile.name, ident), kind=profile.kind, url=url,
            username=profile.username, password=profile.password, vdir=vdir,
            collections=(ident,)))
    return expanded


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _connection_from_args(args):
    """Build a CalDAVClient from --profile / --url / --username / --password."""
    url = getattr(args, "url", None)
    username = getattr(args, "username", None)
    password = getattr(args, "password", None)
    vdir = getattr(args, "vdir", None)
    profile = None
    if getattr(args, "profile", None):
        profile = find_profile(args.profile, home=getattr(args, "home", None))
        url = url or profile.url
        username = username if username is not None else profile.username
        password = password if password is not None else profile.resolved_password()
        vdir = vdir or profile.vdir
    if not url:
        raise ProfileError("give --url URL or --profile NAME")
    client = CalDAVClient(url, username or "", password or "")
    return client, vdir, profile


def _add_connection_args(parser):
    parser.add_argument("--profile", help="profile name from `profiles`")
    parser.add_argument("--url", help="calendar collection URL")
    parser.add_argument("--username", default=None)
    parser.add_argument("--password", default=None)
    parser.add_argument("--home", default=None, help="home directory for profile lookup")
    parser.add_argument("--timeout", type=float, default=30)


def cmd_profiles(args):
    profiles = all_profiles(home=args.home)
    if args.json:
        print(json.dumps([p.as_dict() for p in profiles], indent=2))
        return 0
    if not profiles:
        print("no profiles found", file=sys.stderr)
        return 0
    for prof in profiles:
        print("%-45s %-11s %s" % (prof.name, prof.kind, prof.url))
        if prof.vdir:
            print("%-45s %-11s vdir %s" % ("", "", prof.vdir))
    return 0


def cmd_calendars(args):
    client, _vdir, _profile = _connection_from_args(args)
    if args.create:
        client.ensure_calendar()
        print("created %s" % client.url)
        return 0
    cals = client.discover_calendars()
    if args.json:
        print(json.dumps([c.as_dict() for c in cals], indent=2))
        return 0
    for cal in cals:
        print("%s  %s" % (cal.href, cal.displayname or ""))
    return 0


def cmd_list(args):
    client, _vdir, _profile = _connection_from_args(args)
    items = client.items()
    if args.json:
        print(json.dumps(items, indent=2, sort_keys=True))
        return 0
    for href in sorted(items):
        print("%s  %s" % (href, items[href]))
    return 0


def cmd_get(args):
    client, _vdir, _profile = _connection_from_args(args)
    text, _etag = client.get_event(args.href)
    sys.stdout.write(text if text.endswith("\n") else text + "\n")
    return 0


def cmd_create(args):
    client, vdir, _profile = _connection_from_args(args)
    text = build_event(uid=args.uid, summary=args.summary, start=args.start,
                       end=args.end, description=args.description or "",
                       location=args.location or "")
    href, etag = client.create_event(text, filename=args.filename)
    if vdir:
        Vdir(vdir).write(filename_for(href), text)
    if args.json:
        print(json.dumps({"href": href, "etag": etag}))
    else:
        print("%s  %s" % (href, etag))
    return 0


def cmd_update(args):
    client, vdir, _profile = _connection_from_args(args)
    if args.ics:
        text = pathlib.Path(args.ics).read_text(encoding="utf-8")
        etag = args.etag or client.etag_of(args.href)
    else:
        current, etag = client.get_event(args.href)
        etag = args.etag or etag
        ev = parse_event(current)
        if args.summary is not None:
            ev.summary = args.summary
        if args.description is not None:
            ev.description = args.description
        if args.location is not None:
            ev.location = args.location
        if args.start is not None:
            ev.dtstart = format_ical_datetime(args.start)
        if args.end is not None:
            ev.dtend = format_ical_datetime(args.end)
        ev.last_modified = format_ical_datetime(dt.datetime.now(dt.timezone.utc))
        try:
            ev.sequence = str(int(ev.sequence or "0") + 1)
        except ValueError:
            ev.sequence = "1"
        text = ev.to_ical()
    new_etag = client.update_event(args.href, text, etag=etag)
    if vdir:
        Vdir(vdir).write(filename_for(args.href), text)
    if args.json:
        print(json.dumps({"href": args.href, "etag": new_etag}))
    else:
        print("%s  %s" % (args.href, new_etag))
    return 0


def cmd_delete(args):
    client, vdir, _profile = _connection_from_args(args)
    etag = args.etag or client.etag_of(args.href)
    deleted = client.delete_event(args.href, etag=etag)
    if vdir:
        Vdir(vdir).delete(filename_for(args.href))
    if args.json:
        print(json.dumps({"href": args.href, "deleted": deleted}))
    else:
        print("deleted %s" % args.href if deleted else "already absent: %s" % args.href)
    return 0


def cmd_sync(args):
    client, vdir, profile = _connection_from_args(args)
    targets = []
    if profile is not None and profile.discover and args.discover:
        targets = expand_discovered(profile, client)
    else:
        targets = [Profile(name=profile.name if profile else "cli", kind="cli",
                           url=client.url, username=client.username,
                           password=client.password, vdir=vdir or "")]
    reports = []
    for target in targets:
        if not target.vdir:
            raise ProfileError("profile %r has no local vdir; pass --vdir" % target.name)
        target_client = (client if target.url == client.url
                         else CalDAVClient(target.url, target.username or client.username,
                                           target.password or client.password,
                                           timeout=client.timeout))
        report = sync_once(target.vdir, target_client, conflict=args.conflict,
                           dry_run=args.dry_run)
        report["profile"] = target.name
        report["vdir"] = target.vdir
        reports.append(report)
    if args.json or args.dry_run:
        print(json.dumps(reports, indent=2, sort_keys=True))
        return 0
    for report in reports:
        print("%s: +%d ~%d -%d pulled, +%d ~%d -%d pushed, %d conflicts, %d unchanged"
              % (report["profile"],
                 report["pulled_create"], report["pulled_update"], report["pulled_delete"],
                 report["pushed_create"], report["pushed_update"], report["pushed_delete"],
                 report["conflicts"], report["unchanged"]))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="caldav_sync.py",
        description="Two-way Calendar sync between a vdir of .ics files and CalDAV.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("profiles", help="list profiles found on this machine")
    p.add_argument("--home", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_profiles)

    p = sub.add_parser("calendars", help="list (or --create) calendar collections")
    _add_connection_args(p)
    p.add_argument("--create", action="store_true", help="create this collection")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_calendars)

    p = sub.add_parser("list", help="list item hrefs and etags")
    _add_connection_args(p)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("get", help="print one event's .ics")
    _add_connection_args(p)
    p.add_argument("href")
    p.set_defaults(func=cmd_get)

    p = sub.add_parser("create", help="create an event on the server")
    _add_connection_args(p)
    p.add_argument("--summary", required=True)
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--description", default="")
    p.add_argument("--location", default="")
    p.add_argument("--uid", default=None)
    p.add_argument("--filename", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_create)

    p = sub.add_parser("update", help="update an event on the server")
    _add_connection_args(p)
    p.add_argument("href")
    p.add_argument("--summary", default=None)
    p.add_argument("--start", default=None)
    p.add_argument("--end", default=None)
    p.add_argument("--description", default=None)
    p.add_argument("--location", default=None)
    p.add_argument("--ics", default=None, help="replace with this .ics file's content")
    p.add_argument("--etag", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_update)

    p = sub.add_parser("delete", help="delete an event on the server")
    _add_connection_args(p)
    p.add_argument("href")
    p.add_argument("--etag", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_delete)

    p = sub.add_parser("sync", help="run one two-way sync pass")
    _add_connection_args(p)
    p.add_argument("--vdir", default=None, help="local directory of .ics files")
    p.add_argument("--conflict", choices=("newer", "local", "remote"), default="newer")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--discover", action="store_true",
                   help="expand a discover=True profile via calendar discovery")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_sync)

    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (CalDAVError, ICSError, ProfileError, SyncStateError) as exc:
        print("caldav_sync: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
