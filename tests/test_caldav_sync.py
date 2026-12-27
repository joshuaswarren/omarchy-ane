"""caldav_sync: two-way Calendar sync between a vdir of .ics files and a CalDAV collection.

Unit tests (no network, no server):
  - iCalendar VEVENT parse/build, folding, escaping, conflict stamps
  - the vdir writer (atomic writes, exact reads, conflict copies)
  - the three profile readers: vdirsyncer config, Thunderbird prefs.js, Evolution .source
  - the multistatus XML parsers (etag listing, calendars, principal/home-set)
  - the sync state machine against an in-memory calendar: push/pull create, update
    and delete, conflict policies (newer/local/remote), conflict copies, dry-run,
    race (412) handling and state guards

Integration tests run against a real CalDAV server (Radicale, spawned on a free
localhost port): create/read/update/delete with ETag conditions, 401 auth,
calendar discovery, and end-to-end two-way sync driven by vdirsyncer,
Thunderbird and Evolution profile fixtures. They skip only when `radicale` is
not importable (CI installs it).
"""
import importlib.util
import json
import os
import pathlib
import socket
import subprocess
import sys
import time
import urllib.parse
from types import SimpleNamespace

import pytest

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "tools"
spec = importlib.util.spec_from_file_location("caldav_sync", TOOLS / "caldav_sync.py")
cs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cs)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def make_ics(uid="ev1@test", summary="Event", stamp="20261227T000000Z",
             start="20261228T100000Z", end="20261228T110000Z", extra=""):
    """A minimal VCALENDAR text with CRLF endings, LAST-MODIFIED = stamp."""
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\nBEGIN:VEVENT\r\n"
        "UID:%s\r\nDTSTAMP:%s\r\nLAST-MODIFIED:%s\r\nDTSTART:%s\r\nDTEND:%s\r\n"
        "SUMMARY:%s\r\n%sEND:VEVENT\r\nEND:VCALENDAR\r\n"
        % (uid, stamp, stamp, start, end, summary, extra))


class FakeCalendar:
    """In-memory CalDAV collection with the CalDAVClient method surface."""

    def __init__(self, url="http://dav.test/cal/"):
        self.url = url
        self._items = {}   # href -> (text, etag)
        self._n = 0
        self.puts = []
        self.deletes = []

    # -- test-side seeding ------------------------------------------------

    def seed(self, href, text):
        self._n += 1
        etag = '"e%d"' % self._n
        self._items[href] = (text, etag)
        return etag

    def seed_event(self, uid, text=None, folder="/cal/"):
        href = folder + urllib.parse.quote(uid + ".ics", safe="")
        return href, self.seed(href, text or make_ics(uid))

    def text_of(self, href):
        return self._items[href][0]

    def etag_of(self, href):
        return self._items[href][1]

    # -- CalDAVClient surface --------------------------------------------

    @property
    def collection_path(self):
        return urllib.parse.urlsplit(self.url).path

    def item_href(self, filename):
        return self.collection_path.rstrip("/") + "/" + urllib.parse.quote(filename, safe="")

    def items(self):
        return {href: etag for href, (_text, etag) in self._items.items()}

    def get_event(self, href):
        if href not in self._items:
            raise cs.NotFound(href)
        return self._items[href]

    def put_event(self, href, text, etag=None, create_only=False):
        if create_only and href in self._items:
            raise cs.PreconditionFailed(href)
        if etag is not None and (href not in self._items or self._items[href][1] != etag):
            raise cs.PreconditionFailed(href)
        self._n += 1
        new_etag = '"e%d"' % self._n
        self._items[href] = (text, new_etag)
        self.puts.append((href, etag, create_only))
        return (201 if create_only else 204), new_etag

    def delete_event(self, href, etag=None):
        if href not in self._items:
            return False
        if etag is not None and self._items[href][1] != etag:
            raise cs.PreconditionFailed(href)
        del self._items[href]
        self.deletes.append((href, etag))
        return True


def read_raw(path):
    """File text without newline translation (the vdir stores CRLF exactly)."""
    return path.read_bytes().decode("utf-8")


def sync(vdir, cal, **kwargs):
    return cs.sync_once(str(vdir), cal, **kwargs)


def counts(report):
    return {k: report[k] for k in (
        "pushed_create", "pushed_update", "pushed_delete",
        "pulled_create", "pulled_update", "pulled_delete", "conflicts")}


# ---------------------------------------------------------------------------
# iCalendar
# ---------------------------------------------------------------------------

def test_unfold_joins_space_and_tab_continuations():
    text = "BEGIN:VEVENT\r\nSUMMARY:Long \r\n title\r\nDESCRIPTION:a\r\n\tb\r\nEND:VEVENT\r\n"
    lines = cs.unfold(text)
    assert "SUMMARY:Long title" in lines
    assert "DESCRIPTION:ab" in lines


def test_fold_unfold_round_trips_over_octet_limit():
    line = "DESCRIPTION:" + "日本語" * 40
    folded = cs.fold(line, limit=75)
    assert len(folded) > 1
    assert all(len(part.encode("utf-8")) <= 75 for part in folded[1:])
    assert all(part.startswith(" ") for part in folded[1:])
    assert cs.unfold("\r\n".join(folded)) == [line]


def test_escape_unescape_round_trip():
    raw = "lunch, with; friends\\n two\nlines"
    escaped = cs.escape_text(raw)
    assert "\\," in escaped and "\\;" in escaped and "\\n" in escaped
    assert cs.unescape_text(escaped) == raw


def test_split_property_keeps_quoted_parameters():
    name, params, value = cs.split_property('DTSTART;TZID="America/New_York":20261228T100000')
    assert name == "DTSTART"
    assert params == {"TZID": "America/New_York"}
    assert value == "20261228T100000"


def test_build_event_round_trips_through_parse_event():
    text = cs.build_event(uid="e1@test", summary="Lunch, with; friends",
                          start="2026-12-28T10:00:00Z", end="2026-12-28T11:00:00Z",
                          description="two\nlines", location="Cafe")
    assert "\r\n" in text and text.endswith("\r\n")
    ev = cs.parse_event(text)
    assert ev.uid == "e1@test"
    assert ev.summary == "Lunch, with; friends"
    assert ev.description == "two\nlines"
    assert ev.location == "Cafe"
    assert ev.dtstart == "20261228T100000Z"
    assert ev.dtend == "20261228T110000Z"
    assert ev.stamp is not None


def test_parse_event_keeps_unknown_properties_and_valarm_for_round_trip():
    extra = "RRULE:FREQ=WEEKLY\r\nBEGIN:VALARM\r\nACTION:DISPLAY\r\nTRIGGER:-PT15M\r\nEND:VALARM\r\n"
    ev = cs.parse_event(make_ics(uid="r1@test", extra=extra))
    rendered = ev.to_ical()
    assert "RRULE:FREQ=WEEKLY" in rendered
    assert "BEGIN:VALARM" in rendered and "TRIGGER:-PT15M" in rendered


def test_parse_event_without_vevent_raises():
    with pytest.raises(cs.ICSError):
        cs.parse_event("BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n")


def test_event_stamp_prefers_last_modified_then_dtstamp():
    text = make_ics(stamp="20261227T000000Z")
    text = text.replace("LAST-MODIFIED:20261227T000000Z", "LAST-MODIFIED:20261229T120000Z")
    assert cs.event_stamp(text) == cs.parse_ical_datetime("20261229T120000Z")
    no_lm = text.replace("LAST-MODIFIED:20261229T120000Z\r\n", "")
    assert cs.event_stamp(no_lm) == cs.parse_ical_datetime("20261227T000000Z")


def test_event_uid_and_looks_like_ics():
    text = make_ics(uid="abc@example.com")
    assert cs.event_uid(text) == "abc@example.com"
    assert cs.looks_like_ics(text)
    assert not cs.looks_like_ics("<html>not a calendar</html>")
    assert cs.event_uid("not ical") is None


def test_datetime_parsing_and_formatting():
    assert cs.format_ical_datetime("2026-12-28T10:00:00Z") == "20261228T100000Z"
    assert cs.format_ical_datetime("20261228T100000Z") == "20261228T100000Z"
    with pytest.raises(cs.ICSError):
        cs.format_ical_datetime("not a date")


# ---------------------------------------------------------------------------
# vdir
# ---------------------------------------------------------------------------

def test_vdir_write_read_delete_and_names(tmp_path):
    vdir = cs.Vdir(tmp_path)
    vdir.write("a@test.ics", make_ics("a@test"))
    vdir.write("b@test.ics", make_ics("b@test"))
    (tmp_path / "notes.txt").write_text("ignored")
    (tmp_path / ".hidden.ics").write_text("ignored")
    (tmp_path / ".conflicts").mkdir()
    assert vdir.names() == ["a@test.ics", "b@test.ics"]
    assert vdir.read("a@test.ics") == make_ics("a@test")
    assert vdir.delete("a@test.ics") is True
    assert vdir.delete("a@test.ics") is False
    assert vdir.names() == ["b@test.ics"]


def test_vdir_read_preserves_crlf_bytes_exactly(tmp_path):
    vdir = cs.Vdir(tmp_path)
    vdir.write("x@test.ics", make_ics("x@test"))
    raw = (tmp_path / "x@test.ics").read_bytes()
    assert b"\r\n" in raw
    assert vdir.read("x@test.ics").encode("utf-8") == raw


def test_vdir_write_leaves_no_temp_file_and_replaces_atomically(tmp_path):
    vdir = cs.Vdir(tmp_path)
    vdir.write("x@test.ics", make_ics("x@test", "first"))
    vdir.write("x@test.ics", make_ics("x@test", "second"))
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["x@test.ics"]
    assert "SUMMARY:second" in vdir.read("x@test.ics")


def test_vdir_save_conflict_goes_to_dot_conflicts(tmp_path):
    vdir = cs.Vdir(tmp_path)
    path = vdir.save_conflict("ev.ics", make_ics("ev@test", "lost"))
    assert path.parent.name == ".conflicts"
    assert path.name.endswith("-ev.ics")
    assert read_raw(path) == make_ics("ev@test", "lost")
    assert vdir.names() == []  # not a vdir item


def test_filename_for_percent_decodes_and_sanitizes():
    assert cs.filename_for("/cal/ev1%40test.ics") == "ev1@test.ics"
    assert cs.filename_for("/cal/sub/ev2.ics") == "ev2.ics"
    assert cs.filename_for("/cal/event") == "event.ics"
    odd = cs.filename_for("/cal/..")
    assert odd.endswith(".ics") and not odd.startswith(".")


# ---------------------------------------------------------------------------
# profiles: vdirsyncer
# ---------------------------------------------------------------------------

VDIRSYNCER_CONFIG = """
[general]
status_path = "~/.local/share/vdirsyncer/status/"

[pair personal]
a = "personal_caldav"
b = "personal_vdir"
collections = ["from a", "from b"]
conflict_resolution = "a wins"

[pair work]
a = "work_caldav"
b = "work_vdir"
collections = ["work", "projects"]

[storage personal_caldav]
type = "caldav"
url = "https://dav.example.com/caldav/"
username = "alice"
password = "secret"

[storage personal_vdir]
type = "filesystem"
path = "~/.local/share/vdirsyncer/calendars/"
fileext = ".ics"

[storage work_caldav]
type = "caldav"
url = "https://dav.example.com/caldav/"
username = "bob"
password.fetch = ["command", "/bin/echo", "from-fetch"]

[storage work_vdir]
type = "filesystem"
path = "/srv/calendars"
"""


def test_vdirsyncer_explicit_collections_expand_to_one_profile_each():
    profiles = cs.parse_vdirsyncer_config(VDIRSYNCER_CONFIG)
    by_name = {p.name: p for p in profiles}
    assert set(by_name) == {"personal", "work/work", "work/projects"}
    assert by_name["personal"].discover is True
    assert by_name["personal"].url == "https://dav.example.com/caldav/"
    assert by_name["work/work"].url == "https://dav.example.com/caldav/work/"
    assert by_name["work/work"].vdir == "/srv/calendars/work"
    assert by_name["work/projects"].url == "https://dav.example.com/caldav/projects/"
    assert by_name["work/projects"].vdir == "/srv/calendars/projects"
    assert by_name["personal"].username == "alice"
    assert by_name["personal"].password == "secret"
    assert by_name["work/work"].password_fetch == ("command", "/bin/echo", "from-fetch")


def test_vdirsyncer_password_fetch_runs_command():
    profiles = {p.name: p for p in cs.parse_vdirsyncer_config(VDIRSYNCER_CONFIG)}
    assert profiles["work/work"].resolved_password() == "from-fetch"


def test_vdirsyncer_filesystem_path_expands_user(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    profiles = cs.parse_vdirsyncer_config(VDIRSYNCER_CONFIG)
    personal = {p.name: p for p in profiles}["personal"]
    assert personal.vdir == str(tmp_path / ".local/share/vdirsyncer/calendars")


def test_vdirsyncer_storage_without_pair_still_yields_a_profile():
    text = """
[storage solo]
type = "caldav"
url = "https://dav.example.com/caldav/solo/"
username = "alice"
"""
    profiles = cs.parse_vdirsyncer_config(text)
    assert len(profiles) == 1
    assert profiles[0].name == "solo"
    assert profiles[0].url == "https://dav.example.com/caldav/solo/"
    assert profiles[0].vdir == ""


def test_vdirsyncer_profiles_reads_home_config(tmp_path):
    cfg = tmp_path / ".config/vdirsyncer/config"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(VDIRSYNCER_CONFIG)
    profiles = cs.vdirsyncer_profiles(home=str(tmp_path))
    assert {p.name for p in profiles} == {"personal", "work/work", "work/projects"}


# ---------------------------------------------------------------------------
# profiles: Thunderbird
# ---------------------------------------------------------------------------

THUNDERBIRD_PREFS = """// Mozilla User Preferences
user_pref("calendar.registry.cal-work.type", "caldav");
user_pref("calendar.registry.cal-work.uri", "https://dav.example.com/caldav/alice/work/");
user_pref("calendar.registry.cal-work.name", "Work");
user_pref("calendar.registry.cal-work.username", "alice");
user_pref("calendar.registry.cal-local.type", "storage");
user_pref("calendar.registry.cal-local.uri", "moz-storage-calendar://");
user_pref("mail.account.account1.server", "server1");
"""


def _make_thunderbird_home(home, prefs=THUNDERBIRD_PREFS, profiles_ini=True):
    tb = home / ".thunderbird"
    prof = tb / "abcd.default-release"
    prof.mkdir(parents=True)
    (prof / "prefs.js").write_text(prefs)
    if profiles_ini:
        (tb / "profiles.ini").write_text(
            "[Profile0]\nName=default-release\nIsRelative=1\n"
            "Path=abcd.default-release\nDefault=1\n\n[General]\nStartWithLastProfile=1\n")
    return prof


def test_thunderbird_profiles_reads_profiles_ini_and_prefs(tmp_path):
    _make_thunderbird_home(tmp_path)
    profiles = cs.thunderbird_profiles(home=str(tmp_path))
    assert len(profiles) == 1
    prof = profiles[0]
    assert prof.name == "thunderbird:Work"
    assert prof.kind == "thunderbird"
    assert prof.url == "https://dav.example.com/caldav/alice/work/"
    assert prof.username == "alice"
    assert prof.vdir == str(tmp_path / ".local/share/caldav-sync/thunderbird/cal-work")


def test_thunderbird_profiles_fall_back_to_glob_without_profiles_ini(tmp_path):
    _make_thunderbird_home(tmp_path, profiles_ini=False)
    profiles = cs.thunderbird_profiles(home=str(tmp_path))
    assert [p.name for p in profiles] == ["thunderbird:Work"]


def test_thunderbird_profiles_empty_home_returns_nothing(tmp_path):
    assert cs.thunderbird_profiles(home=str(tmp_path)) == []


# ---------------------------------------------------------------------------
# profiles: Evolution
# ---------------------------------------------------------------------------

EVOLUTION_SOURCE = """[Data Source]
DisplayName=Personal Calendar
Enabled=true

[Authentication]
Method=plain/password
Host=caldav.example.com
Port=8443
User=alice
Protocol=https

[Security]
Secure=true

[CalDAV]
RelativeUri=/dav/calendars/alice/personal/
BackendName=caldav

[Calendar]
BackendName=caldav
"""


def _make_evolution_home(home, source=EVOLUTION_SOURCE, name="work.source"):
    src = home / ".config/evolution/sources"
    src.mkdir(parents=True, exist_ok=True)
    (src / name).write_text(source)
    return src / name


def test_evolution_profiles_reads_source_file(tmp_path):
    _make_evolution_home(tmp_path)
    profiles = cs.evolution_profiles(home=str(tmp_path))
    assert len(profiles) == 1
    prof = profiles[0]
    assert prof.name == "evolution:Personal Calendar"
    assert prof.kind == "evolution"
    assert prof.url == "https://caldav.example.com:8443/dav/calendars/alice/personal/"
    assert prof.username == "alice"
    assert prof.vdir == str(tmp_path / ".local/share/caldav-sync/evolution/work")


def test_evolution_default_port_is_omitted_and_http_kept(tmp_path):
    source = EVOLUTION_SOURCE.replace("Port=8443", "Port=443")
    _make_evolution_home(tmp_path, source)
    assert cs.evolution_profiles(home=str(tmp_path))[0].url == \
        "https://caldav.example.com/dav/calendars/alice/personal/"

    _make_evolution_home(tmp_path, EVOLUTION_SOURCE.replace("Protocol=https", "Protocol=http")
                         .replace("Port=8443", "Port=80"), name="plain.source")
    urls = {p.url for p in cs.evolution_profiles(home=str(tmp_path))}
    assert "http://caldav.example.com/dav/calendars/alice/personal/" in urls


def test_evolution_skips_non_caldav_sources(tmp_path):
    local = EVOLUTION_SOURCE.replace("BackendName=caldav", "BackendName=local").replace(
        "[CalDAV]\nRelativeUri=/dav/calendars/alice/personal/\n", "")
    _make_evolution_home(tmp_path, local, name="local.source")
    assert cs.evolution_profiles(home=str(tmp_path)) == []


# ---------------------------------------------------------------------------
# profiles: all_profiles / find_profile
# ---------------------------------------------------------------------------

def _make_all_profile_home(tmp_path):
    cfg = tmp_path / ".config/vdirsyncer/config"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(VDIRSYNCER_CONFIG)
    _make_thunderbird_home(tmp_path)
    _make_evolution_home(tmp_path)


def test_all_profiles_merges_all_three_sources(tmp_path):
    _make_all_profile_home(tmp_path)
    kinds = [p.kind for p in cs.all_profiles(home=str(tmp_path))]
    assert kinds.count("vdirsyncer") == 3
    assert kinds.count("thunderbird") == 1
    assert kinds.count("evolution") == 1


def test_find_profile_by_name_and_kind_prefix(tmp_path):
    _make_all_profile_home(tmp_path)
    home = str(tmp_path)
    assert cs.find_profile("work/work", home=home).kind == "vdirsyncer"
    assert cs.find_profile("thunderbird:Work", home=home).kind == "thunderbird"
    assert cs.find_profile("evolution:Personal Calendar", home=home).kind == "evolution"
    with pytest.raises(cs.ProfileError):
        cs.find_profile("nope", home=home)


def test_no_profiles_in_an_empty_home(tmp_path):
    assert cs.all_profiles(home=str(tmp_path)) == []


# ---------------------------------------------------------------------------
# multistatus XML parsing
# ---------------------------------------------------------------------------

PROPFIND_CALENDARS_XML = """<?xml version="1.0" encoding="utf-8"?>
<multistatus xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">
  <response>
    <href>/alice/</href>
    <propstat><prop><resourcetype><collection/></resourcetype></prop>
      <status>HTTP/1.1 200 OK</status></propstat>
  </response>
  <response>
    <href>/alice/cal/</href>
    <propstat><prop>
      <resourcetype><collection/><C:calendar/></resourcetype>
      <displayname>alice/cal</displayname>
      <C:getctag>ctag-1</C:getctag>
    </prop><status>HTTP/1.1 200 OK</status></propstat>
  </response>
</multistatus>
"""

ETAG_XML = """<?xml version="1.0" encoding="utf-8"?>
<multistatus xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">
  <response>
    <href>/alice/cal/ev1%40test.ics</href>
    <propstat><prop><getetag>"abc123"</getetag></prop>
      <status>HTTP/1.1 200 OK</status></propstat>
    <propstat><prop><getcontenttype/></prop>
      <status>HTTP/1.1 404 Not Found</status></propstat>
  </response>
</multistatus>
"""


def test_parse_etag_list_ignores_non_200_propstats():
    assert cs.parse_etag_list(ETAG_XML) == {"/alice/cal/ev1%40test.ics": '"abc123"'}


def test_parse_calendars_keeps_only_calendar_collections():
    cals = cs.parse_calendars(PROPFIND_CALENDARS_XML)
    assert len(cals) == 1
    assert cals[0]["href"] == "/alice/cal/"
    assert cals[0]["displayname"] == "alice/cal"
    assert cals[0]["ctag"] == "ctag-1"


def test_parse_principal_and_home_set_hrefs():
    principal = """<?xml version="1.0"?><multistatus xmlns="DAV:"><response><href>/</href>
    <propstat><prop><current-user-principal><href>/alice/principal/</href>
    </current-user-principal></prop><status>HTTP/1.1 200 OK</status></propstat></response></multistatus>"""
    home = """<?xml version="1.0"?>
    <multistatus xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav"><response><href>/p/</href>
    <propstat><prop><C:calendar-home-set><href>/alice/</href></C:calendar-home-set></prop>
    <status>HTTP/1.1 200 OK</status></propstat></response></multistatus>"""
    assert cs.parse_current_user_principal(principal) == "/alice/principal/"
    assert cs.parse_calendar_home_set(home) == "/alice/"


def test_client_rejects_non_http_url():
    with pytest.raises(cs.CalDAVError):
        cs.CalDAVClient("ftp://example.com/cal/")


def test_normalize_href_makes_urls_and_paths_agree():
    client = cs.CalDAVClient("http://dav.example.com/cal/")
    assert client.normalize_href("http://dav.example.com/cal/a%40b.ics") == "/cal/a%40b.ics"
    assert client.normalize_href("/cal/a%40b.ics") == "/cal/a%40b.ics"
    assert client.item_href("a@b.ics") == "/cal/a%40b.ics"
    assert client.item_url("a@b.ics") == "http://dav.example.com/cal/a%40b.ics"


def test_discover_calendars_walks_principal_and_home_without_a_server():
    client = cs.CalDAVClient("http://dav.example.com/", "alice", "secret")
    no_calendar_xml = """<?xml version="1.0"?><multistatus xmlns="DAV:">
    <response><href>/</href><propstat><prop><resourcetype><collection/></resourcetype>
    </prop><status>HTTP/1.1 200 OK</status></propstat></response></multistatus>"""
    principal_xml = """<?xml version="1.0"?><multistatus xmlns="DAV:"><response><href>/</href>
    <propstat><prop><current-user-principal><href>/alice/principal/</href>
    </current-user-principal></prop><status>HTTP/1.1 200 OK</status></propstat></response></multistatus>"""
    home_xml = """<?xml version="1.0"?><multistatus xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">
    <response><href>/alice/principal/</href><propstat><prop>
    <C:calendar-home-set><href>/alice/</href></C:calendar-home-set></prop>
    <status>HTTP/1.1 200 OK</status></propstat></response></multistatus>"""
    seen = []

    def fake_request(method, url, body=None, headers=None):
        seen.append((method, url, (headers or {}).get("Depth", "0")))
        if url == "http://dav.example.com/" and method == "PROPFIND":
            if headers.get("Depth") == "0":
                return cs.Response(207, {}, (principal_xml if "principal" in body
                                             else no_calendar_xml).encode())
            return cs.Response(207, {}, no_calendar_xml.encode())
        if url == "http://dav.example.com/alice/principal/":
            return cs.Response(207, {}, home_xml.encode())
        if url == "http://dav.example.com/alice/":
            return cs.Response(207, {}, PROPFIND_CALENDARS_XML.encode())
        raise AssertionError("unexpected request %s %s" % (method, url))

    client.request = fake_request
    cals = client.discover_calendars()
    assert [c.href for c in cals] == ["/alice/cal/"]
    assert ("PROPFIND", "http://dav.example.com/alice/principal/", "0") in seen


# ---------------------------------------------------------------------------
# two-way sync against the in-memory calendar
# ---------------------------------------------------------------------------

def test_local_new_event_is_pushed_with_if_none_match(tmp_path):
    cal = FakeCalendar()
    vdir = cs.Vdir(tmp_path)
    vdir.write("ev1@test.ics", make_ics("ev1@test"))
    report = sync(tmp_path, cal)
    assert counts(report)["pushed_create"] == 1
    href = "/cal/ev1%40test.ics"
    assert href in cal.items()
    assert cal.puts == [(href, None, True)]  # create_only -> If-None-Match: *
    state = json.loads((tmp_path / cs.STATE_NAME).read_text())
    assert state["items"][href]["file"] == "ev1@test.ics"
    assert state["items"][href]["etag"] == cal.etag_of(href)


def test_remote_new_event_is_pulled_into_the_vdir(tmp_path):
    cal = FakeCalendar()
    href, _etag = cal.seed_event("r1@test", make_ics("r1@test", "Remote"))
    report = sync(tmp_path, cal)
    assert counts(report)["pulled_create"] == 1
    assert read_raw(tmp_path / "r1@test.ics") == make_ics("r1@test", "Remote")
    assert json.loads((tmp_path / cs.STATE_NAME).read_text())["items"][href]["file"] == "r1@test.ics"


def test_second_sync_after_convergence_is_a_noop(tmp_path):
    cal = FakeCalendar()
    cs.Vdir(tmp_path).write("ev1@test.ics", make_ics("ev1@test"))
    cal.seed_event("r1@test")
    first = sync(tmp_path, cal)
    assert counts(first)["pushed_create"] == 1 and counts(first)["pulled_create"] == 1
    cal.puts.clear()
    cal.deletes.clear()
    second = sync(tmp_path, cal)
    assert counts(second) == {k: 0 for k in counts(second)}
    assert second["unchanged"] == 2
    assert cal.puts == [] and cal.deletes == []


def test_local_edit_pushes_an_update_guarded_by_the_stored_etag(tmp_path):
    cal = FakeCalendar()
    vdir = cs.Vdir(tmp_path)
    vdir.write("ev1@test.ics", make_ics("ev1@test", "Before"))
    sync(tmp_path, cal)
    href = "/cal/ev1%40test.ics"
    first_etag = cal.etag_of(href)
    cal.puts.clear()

    vdir.write("ev1@test.ics", make_ics("ev1@test", "After"))
    report = sync(tmp_path, cal)
    assert counts(report)["pushed_update"] == 1
    assert cal.puts == [(href, first_etag, False)]
    assert "SUMMARY:After" in cal.text_of(href)


def test_remote_edit_pulls_when_the_local_file_is_unchanged(tmp_path):
    cal = FakeCalendar()
    href, _ = cal.seed_event("r1@test", make_ics("r1@test", "Before"))
    sync(tmp_path, cal)
    cal.seed(href, make_ics("r1@test", "After", stamp="20261228T000000Z"))
    report = sync(tmp_path, cal)
    assert counts(report)["pulled_update"] == 1
    assert "SUMMARY:After" in (tmp_path / "r1@test.ics").read_text()


def test_local_delete_pushes_a_guarded_delete(tmp_path):
    cal = FakeCalendar()
    vdir = cs.Vdir(tmp_path)
    vdir.write("ev1@test.ics", make_ics("ev1@test"))
    sync(tmp_path, cal)
    href = "/cal/ev1%40test.ics"
    etag = cal.etag_of(href)
    vdir.delete("ev1@test.ics")
    report = sync(tmp_path, cal)
    assert counts(report)["pushed_delete"] == 1
    assert href not in cal.items()
    assert cal.deletes == [(href, etag)]
    assert href not in json.loads((tmp_path / cs.STATE_NAME).read_text())["items"]


def test_remote_delete_removes_the_local_file(tmp_path):
    cal = FakeCalendar()
    href, _ = cal.seed_event("r1@test")
    sync(tmp_path, cal)
    assert (tmp_path / "r1@test.ics").exists()
    del cal._items[href]
    report = sync(tmp_path, cal)
    assert counts(report)["pulled_delete"] == 1
    assert not (tmp_path / "r1@test.ics").exists()


def test_both_changed_newer_local_stamp_wins(tmp_path):
    cal = FakeCalendar()
    href, _ = cal.seed_event("r1@test", make_ics("r1@test", "Base", stamp="20261227T000000Z"))
    sync(tmp_path, cal)
    vdir = cs.Vdir(tmp_path)
    vdir.write("r1@test.ics", make_ics("r1@test", "Local newer", stamp="20261229T000000Z"))
    cal.seed(href, make_ics("r1@test", "Remote older", stamp="20261228T000000Z"))
    report = sync(tmp_path, cal)
    assert report["conflicts"] == 1
    assert counts(report)["pushed_update"] == 1
    assert "Local newer" in cal.text_of(href)


def test_both_changed_newer_remote_stamp_wins_and_keeps_local_copy(tmp_path):
    cal = FakeCalendar()
    href, _ = cal.seed_event("r1@test", make_ics("r1@test", "Base", stamp="20261227T000000Z"))
    sync(tmp_path, cal)
    vdir = cs.Vdir(tmp_path)
    local_text = make_ics("r1@test", "Local older", stamp="20261228T000000Z")
    vdir.write("r1@test.ics", local_text)
    cal.seed(href, make_ics("r1@test", "Remote newer", stamp="20261229T000000Z"))
    report = sync(tmp_path, cal)
    assert report["conflicts"] == 1
    assert counts(report)["pulled_update"] == 1
    assert "Remote newer" in (tmp_path / "r1@test.ics").read_text()
    copies = list((tmp_path / ".conflicts").glob("*-r1@test.ics"))
    assert len(copies) == 1 and read_raw(copies[0]) == local_text


def test_conflict_policy_local_forces_local_win(tmp_path):
    cal = FakeCalendar()
    href, _ = cal.seed_event("r1@test", make_ics("r1@test", "Base", stamp="20261227T000000Z"))
    sync(tmp_path, cal)
    cs.Vdir(tmp_path).write("r1@test.ics",
                            make_ics("r1@test", "Local", stamp="20261228T000000Z"))
    cal.seed(href, make_ics("r1@test", "Remote newer", stamp="20261229T000000Z"))
    report = sync(tmp_path, cal, conflict="local")
    assert counts(report)["pushed_update"] == 1
    assert "SUMMARY:Local" in cal.text_of(href)


def test_conflict_policy_remote_forces_remote_win(tmp_path):
    cal = FakeCalendar()
    href, _ = cal.seed_event("r1@test", make_ics("r1@test", "Base", stamp="20261227T000000Z"))
    sync(tmp_path, cal)
    cs.Vdir(tmp_path).write("r1@test.ics",
                            make_ics("r1@test", "Local", stamp="20261229T000000Z"))
    cal.seed(href, make_ics("r1@test", "Remote", stamp="20261228T000000Z"))
    report = sync(tmp_path, cal, conflict="remote")
    assert counts(report)["pulled_update"] == 1
    assert "SUMMARY:Remote" in (tmp_path / "r1@test.ics").read_text()


def test_local_edit_against_remote_delete_recreates_the_remote_item(tmp_path):
    cal = FakeCalendar()
    href, _ = cal.seed_event("r1@test", make_ics("r1@test", "Base"))
    sync(tmp_path, cal)
    cs.Vdir(tmp_path).write("r1@test.ics", make_ics("r1@test", "Edited"))
    del cal._items[href]
    report = sync(tmp_path, cal)
    assert report["conflicts"] == 1
    assert counts(report)["pushed_create"] == 1
    assert "Edited" in cal.text_of(href)


def test_local_delete_against_remote_edit_deletes_remote_by_default(tmp_path):
    cal = FakeCalendar()
    href, _ = cal.seed_event("r1@test", make_ics("r1@test", "Base"))
    sync(tmp_path, cal)
    cs.Vdir(tmp_path).delete("r1@test.ics")
    cal.seed(href, make_ics("r1@test", "Remote edit", stamp="20261229T000000Z"))
    report = sync(tmp_path, cal)
    assert counts(report)["pushed_delete"] == 1
    assert href not in cal.items()


def test_remote_policy_restores_a_remotely_edited_item_on_local_delete(tmp_path):
    cal = FakeCalendar()
    href, _ = cal.seed_event("r1@test", make_ics("r1@test", "Base"))
    sync(tmp_path, cal)
    cs.Vdir(tmp_path).delete("r1@test.ics")
    cal.seed(href, make_ics("r1@test", "Remote edit", stamp="20261229T000000Z"))
    report = sync(tmp_path, cal, conflict="remote")
    assert counts(report)["pulled_update"] == 1
    assert "Remote edit" in (tmp_path / "r1@test.ics").read_text()


def test_untracked_local_file_colliding_with_a_remote_item_is_a_conflict(tmp_path):
    cal = FakeCalendar()
    href, _ = cal.seed_event("ev1@test", make_ics("ev1@test", "Remote", stamp="20261229T000000Z"))
    vdir = cs.Vdir(tmp_path)
    vdir.write("ev1@test.ics", make_ics("ev1@test", "Local", stamp="20261228T000000Z"))
    report = sync(tmp_path, cal)  # no state: both sides have the item
    assert report["conflicts"] == 1
    assert counts(report)["pulled_create"] == 1
    assert "SUMMARY:Remote" in (tmp_path / "ev1@test.ics").read_text()
    assert len(list((tmp_path / ".conflicts").glob("*-ev1@test.ics"))) == 1


def test_non_ical_files_in_the_vdir_are_skipped(tmp_path):
    cal = FakeCalendar()
    (tmp_path / "notes.txt").write_text("not an event")
    (tmp_path / "broken.ics").write_text("not a calendar either")
    report = sync(tmp_path, cal)
    assert report["skipped"] == 1  # only .ics files are candidates; the .txt is invisible
    assert report["pushed_create"] == 0
    assert cal.puts == []
    assert (tmp_path / "notes.txt").exists()


def test_dry_run_plans_without_touching_server_or_disk(tmp_path):
    cal = FakeCalendar()
    cal.seed_event("r1@test")
    vdir = cs.Vdir(tmp_path)
    vdir.write("l1@test.ics", make_ics("l1@test"))
    before = sorted(p.name for p in tmp_path.iterdir())
    report = sync(tmp_path, cal, dry_run=True)
    assert counts(report)["pushed_create"] == 1
    assert counts(report)["pulled_create"] == 1
    assert cal.puts == [] and len(cal.items()) == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == before
    assert not (tmp_path / cs.STATE_NAME).exists()


def test_state_file_is_bound_to_its_collection(tmp_path):
    cal = FakeCalendar("http://dav.test/cal-a/")
    cs.Vdir(tmp_path).write("ev1@test.ics", make_ics("ev1@test"))
    sync(tmp_path, cal)
    other = FakeCalendar("http://dav.test/cal-b/")
    with pytest.raises(cs.SyncStateError):
        sync(tmp_path, other)


def test_corrupt_state_file_is_refused(tmp_path):
    (tmp_path / cs.STATE_NAME).write_text("{not json")
    with pytest.raises(cs.SyncStateError):
        sync(tmp_path, FakeCalendar())


def test_unknown_conflict_policy_is_refused(tmp_path):
    with pytest.raises(ValueError):
        sync(tmp_path, FakeCalendar(), conflict="mine")


def test_sync_leaves_no_temp_files_next_to_the_state(tmp_path):
    cal = FakeCalendar()
    cal.seed_event("r1@test")
    ccs = cs.Vdir(tmp_path)
    ccs.write("l1@test.ics", make_ics("l1@test"))
    sync(tmp_path, cal)
    leftovers = [p.name for p in tmp_path.iterdir()
                 if p.name.startswith(".") and p.name != cs.STATE_NAME]
    assert leftovers == []


class RacingCalendar(FakeCalendar):
    """Changes one item's etag right before an If-Match PUT lands (a 412 race)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.raced = False

    def put_event(self, href, text, etag=None, create_only=False):
        if not self.raced and etag is not None and href in self._items:
            self.raced = True
            old_text, _old_etag = self._items[href]
            self.seed(href, old_text.replace("Base", "Concurrent"))
        return super().put_event(href, text, etag=etag, create_only=create_only)


def test_a_412_race_during_push_resolves_as_a_conflict_not_a_crash(tmp_path):
    cal = RacingCalendar()
    href, _ = cal.seed_event("r1@test", make_ics("r1@test", "Base", stamp="20261227T000000Z"))
    sync(tmp_path, cal)
    cs.Vdir(tmp_path).write("r1@test.ics",
                            make_ics("r1@test", "Local", stamp="20261229T000000Z"))
    report = sync(tmp_path, cal)
    assert cal.raced is True
    assert report["conflicts"] == 1
    # local stamp is newer than the concurrent one, so the retry pushes local
    assert "SUMMARY:Local" in cal.text_of(href)


def test_expand_discovered_builds_one_profile_per_calendar(tmp_path):
    client = SimpleNamespace(
        url="https://dav.example.com/",
        discover_calendars=lambda: [
            cs.Calendar("/alice/cal-a/", "Cal A"),
            cs.Calendar("/alice/cal-b/", "Cal B")],
        resolve=lambda href: "https://dav.example.com" + href)
    profile = cs.Profile(name="personal", kind="vdirsyncer",
                         url="https://dav.example.com/", username="alice",
                         password="secret", vdir=str(tmp_path), discover=True)
    expanded = cs.expand_discovered(profile, client)
    assert [p.name for p in expanded] == ["personal/cal-a", "personal/cal-b"]
    assert [p.url for p in expanded] == ["https://dav.example.com/alice/cal-a/",
                                         "https://dav.example.com/alice/cal-b/"]
    assert [p.vdir for p in expanded] == [str(tmp_path / "cal-a"), str(tmp_path / "cal-b")]


# ---------------------------------------------------------------------------
# CLI (no server)
# ---------------------------------------------------------------------------

def test_cli_profiles_json_lists_the_three_readers(tmp_path, capsys):
    _make_all_profile_home(tmp_path)
    assert cs.main(["profiles", "--home", str(tmp_path), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert {item["kind"] for item in payload} == {"vdirsyncer", "thunderbird", "evolution"}


def test_cli_without_url_or_profile_refuses(capsys):
    assert cs.main(["list"]) == 1
    assert "give --url URL or --profile NAME" in capsys.readouterr().err


def test_cli_unknown_profile_refuses(tmp_path, capsys):
    assert cs.main(["sync", "--profile", "nope", "--home", str(tmp_path)]) == 1
    assert "no profile named" in capsys.readouterr().err


def test_cli_sync_requires_a_local_vdir(tmp_path, capsys):
    cfg = tmp_path / ".config/vdirsyncer/config"
    cfg.parent.mkdir(parents=True)
    cfg.write_text('[storage cal]\ntype = "caldav"\nurl = "http://127.0.0.1:1/cal/"\n')
    assert cs.main(["sync", "--profile", "cal", "--home", str(tmp_path)]) == 1
    assert "no local vdir" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# integration: a real CalDAV server (Radicale)
# ---------------------------------------------------------------------------

def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_for_port(port, proc, timeout=20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            out = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
            raise RuntimeError("radicale exited early: %s" % out)
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("radicale did not open port %d in %.0fs" % (port, timeout))


@pytest.fixture(scope="module")
def radicale_server(tmp_path_factory):
    """A Radicale CalDAV server on a free localhost port, auth = none.

    CALDAV_TEST_URL points the suite at an already-running test CalDAV
    instance (the caldav-sync CI job starts one before pytest); nothing is
    spawned then and the module-scoped fixture only carries the base URL.
    """
    pytest.importorskip("radicale")
    external = os.environ.get("CALDAV_TEST_URL")
    if external:
        yield {"url": external.rstrip("/"), "external": True}
        return
    root = tmp_path_factory.mktemp("radicale")
    port = _free_port()
    cfg = root / "config"
    cfg.write_text(
        "[server]\nhosts = 127.0.0.1:%d\n"
        "[auth]\ntype = none\n"
        "[storage]\nfilesystem_folder = %s\n"
        "[logging]\nlevel = warning\n" % (port, root / "data"))
    proc = subprocess.Popen([sys.executable, "-m", "radicale", "--config", str(cfg)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        _wait_for_port(port, proc)
    except BaseException:
        proc.terminate()
        proc.wait(timeout=10)
        raise
    yield {"url": "http://127.0.0.1:%d" % port, "port": port, "root": root}
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


@pytest.fixture(scope="module")
def radicale_auth_server(tmp_path_factory):
    """A Radicale CalDAV server requiring Basic auth (htpasswd, plain)."""
    pytest.importorskip("radicale")
    root = tmp_path_factory.mktemp("radicale-auth")
    port = _free_port()
    htpasswd = root / "users"
    htpasswd.write_text("alice:secret\n")
    cfg = root / "config"
    cfg.write_text(
        "[server]\nhosts = 127.0.0.1:%d\n"
        "[auth]\ntype = htpasswd\nhtpasswd_filename = %s\nhtpasswd_encryption = plain\n"
        "[storage]\nfilesystem_folder = %s\n"
        "[logging]\nlevel = warning\n" % (port, htpasswd, root / "data"))
    proc = subprocess.Popen([sys.executable, "-m", "radicale", "--config", str(cfg)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        _wait_for_port(port, proc)
    except BaseException:
        proc.terminate()
        proc.wait(timeout=10)
        raise
    yield {"url": "http://127.0.0.1:%d" % port, "port": port, "root": root}
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


@pytest.fixture
def caldav_calendar(radicale_server, request):
    """A fresh calendar collection per test: (client, url)."""
    slug = "cal-" + "".join(ch if ch.isalnum() else "-" for ch in request.node.name)[:40]
    url = "%s/alice/%s/" % (radicale_server["url"], slug)
    client = cs.CalDAVClient(url)
    client.ensure_calendar()
    return client, url


def test_radicale_crud_create_read_update_delete(caldav_calendar):
    client, url = caldav_calendar
    text = make_ics("ev1@test", "First cut")
    href, etag = client.create_event(text)
    assert href == "/alice/%s/ev1%%40test.ics" % url.rstrip("/").rsplit("/", 1)[-1]
    assert client.items()[href] == etag

    got, got_etag = client.get_event(href)
    assert "SUMMARY:First cut" in got
    assert got_etag == etag

    updated = make_ics("ev1@test", "Second cut")
    new_etag = client.update_event(href, updated, etag=etag)
    assert new_etag != etag
    assert "SUMMARY:Second cut" in client.get_event(href)[0]

    # a stale etag is refused, not overwritten
    with pytest.raises(cs.PreconditionFailed):
        client.update_event(href, make_ics("ev1@test", "Stale write"), etag=etag)

    assert client.delete_event(href, etag=new_etag) is True
    assert href not in client.items()
    with pytest.raises(cs.NotFound):
        client.get_event(href)
    assert client.delete_event(href) is False


def test_radicale_create_only_refuses_a_collision(caldav_calendar):
    client, _url = caldav_calendar
    client.create_event(make_ics("ev1@test"))
    with pytest.raises(cs.PreconditionFailed):
        client.create_event(make_ics("ev1@test", "Second"))


def test_radicale_discovery_finds_the_calendar(caldav_calendar, radicale_server):
    client, url = caldav_calendar
    base = cs.CalDAVClient(radicale_server["url"] + "/alice/")
    hrefs = [c.href for c in base.discover_calendars()]
    assert urllib.parse.urlsplit(url).path in hrefs


def test_radicale_conditional_delete_refuses_a_stale_etag(caldav_calendar):
    client, _url = caldav_calendar
    href, etag = client.create_event(make_ics("ev1@test"))
    client.update_event(href, make_ics("ev1@test", "Changed"), etag=etag)
    with pytest.raises(cs.PreconditionFailed):
        client.delete_event(href, etag=etag)
    assert href in client.items()


def test_radicale_auth_requires_credentials(radicale_auth_server):
    url = radicale_auth_server["url"] + "/alice/cal/"
    good = cs.CalDAVClient(url, "alice", "secret")
    good.ensure_calendar()
    _, etag = good.create_event(make_ics("auth@test"))
    assert etag

    with pytest.raises(cs.AuthError):
        cs.CalDAVClient(url, "alice", "wrong").items()
    with pytest.raises(cs.AuthError):
        cs.CalDAVClient(url).items()


def test_radicale_ensure_calendar_is_idempotent(caldav_calendar):
    client, url = caldav_calendar
    client.ensure_calendar()
    client.ensure_calendar()
    hrefs = [c.href for c in cs.CalDAVClient(url).discover_calendars()]
    assert urllib.parse.urlsplit(url).path in hrefs


def test_radicale_cli_crud_round_trip(caldav_calendar, capsys):
    _client, url = caldav_calendar
    assert cs.main(["create", "--url", url, "--summary", "CLI event",
                    "--start", "2026-12-28T10:00:00Z", "--end", "2026-12-28T11:00:00Z",
                    "--uid", "cli@test", "--json"]) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["href"].endswith("/cli%40test.ics")

    assert cs.main(["list", "--url", url, "--json"]) == 0
    listing = json.loads(capsys.readouterr().out)
    assert created["href"] in listing

    assert cs.main(["get", "--url", url, created["href"]]) == 0
    assert "SUMMARY:CLI event" in capsys.readouterr().out

    assert cs.main(["update", "--url", url, created["href"], "--summary", "CLI renamed",
                    "--json"]) == 0
    updated = json.loads(capsys.readouterr().out)
    assert updated["etag"] != created["etag"]
    assert cs.main(["get", "--url", url, created["href"]]) == 0
    assert "SUMMARY:CLI renamed" in capsys.readouterr().out

    assert cs.main(["delete", "--url", url, created["href"], "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["deleted"] is True
    assert cs.main(["list", "--url", url, "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {}


def test_end_to_end_sync_round_trips_against_radicale(caldav_calendar, tmp_path):
    client, _url = caldav_calendar
    vdir = tmp_path / "vdir"
    vdir.mkdir()
    (vdir / "ev1@test.ics").write_text(make_ics("ev1@test", "Local"), newline="")

    remote_href, _ = client.create_event(make_ics("r1@test", "Remote"))

    report = sync(vdir, client)
    assert counts(report)["pushed_create"] == 1
    assert counts(report)["pulled_create"] == 1
    hrefs = client.items()
    assert any("ev1%40test.ics" in h for h in hrefs)
    assert (vdir / "r1@test.ics").exists()

    # local edit -> pushed with If-Match
    (vdir / "ev1@test.ics").write_text(make_ics("ev1@test", "Local edited"), newline="")
    report = sync(vdir, client)
    assert counts(report)["pushed_update"] == 1
    ev1_href = [h for h in client.items() if "ev1%40test.ics" in h][0]
    assert "SUMMARY:Local edited" in client.get_event(ev1_href)[0]

    # remote edit -> pulled
    client.update_event(remote_href, make_ics("r1@test", "Remote edited"),
                        etag=client.etag_of(remote_href))
    report = sync(vdir, client)
    assert counts(report)["pulled_update"] == 1
    assert "SUMMARY:Remote edited" in read_raw(vdir / "r1@test.ics")

    # local delete -> remote delete
    (vdir / "ev1@test.ics").unlink()
    report = sync(vdir, client)
    assert counts(report)["pushed_delete"] == 1
    assert ev1_href not in client.items()

    # remote delete -> local delete
    client.delete_event(remote_href, etag=client.etag_of(remote_href))
    report = sync(vdir, client)
    assert counts(report)["pulled_delete"] == 1
    assert not (vdir / "r1@test.ics").exists()
    assert client.items() == {}


def test_end_to_end_sync_vdirsyncer_profile(caldav_calendar, radicale_server, tmp_path,
                                            capsys):
    client, url = caldav_calendar
    slug = urllib.parse.urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    home = tmp_path / "home"
    vdir_root = home / ".local/share/vdirsyncer/calendars"
    cfg = home / ".config/vdirsyncer/config"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(
        '[general]\nstatus_path = "%s/status/"\n\n'
        '[pair work]\na = "work_caldav"\nb = "work_vdir"\ncollections = ["%s"]\n\n'
        '[storage work_caldav]\ntype = "caldav"\nurl = "%s/alice/"\n'
        'username = ""\npassword = ""\n\n'
        '[storage work_vdir]\ntype = "filesystem"\npath = "%s"\nfileext = ".ics"\n'
        % (home, slug, radicale_server["url"], vdir_root))
    vdir = vdir_root / slug
    vdir.mkdir(parents=True)
    (vdir / "ev1@test.ics").write_text(make_ics("ev1@test", "From vdirsyncer vdir"),
                                        newline="")
    client.create_event(make_ics("r1@test", "From CalDAV"))

    assert cs.main(["sync", "--profile", "work/%s" % slug,
                    "--home", str(home), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)[0]
    assert report["pushed_create"] == 1 and report["pulled_create"] == 1
    assert (vdir / "r1@test.ics").exists()
    assert any("ev1%40test.ics" in h for h in client.items())

    # converge: a second pass is a no-op
    assert cs.main(["sync", "--profile", "work/%s" % slug,
                    "--home", str(home), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)[0]
    assert report["unchanged"] == 2 and report["pushed_update"] == 0


def test_end_to_end_sync_thunderbird_profile(caldav_calendar, radicale_server, tmp_path,
                                             capsys):
    client, url = caldav_calendar
    home = tmp_path / "home"
    prof = home / ".thunderbird" / "abc.default-release"
    prof.mkdir(parents=True)
    (home / ".thunderbird/profiles.ini").write_text(
        "[Profile0]\nName=default\nIsRelative=1\nPath=abc.default-release\nDefault=1\n")
    (prof / "prefs.js").write_text(
        'user_pref("calendar.registry.cal1.type", "caldav");\n'
        'user_pref("calendar.registry.cal1.uri", "%s");\n'
        'user_pref("calendar.registry.cal1.name", "Work");\n' % url)
    client.create_event(make_ics("tb1@test", "Thunderbird calendar event"))

    assert cs.main(["profiles", "--home", str(home), "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [p["name"] for p in listed] == ["thunderbird:Work"]

    assert cs.main(["sync", "--profile", "thunderbird:Work",
                    "--home", str(home), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)[0]
    assert report["pulled_create"] == 1
    vdir = home / ".local/share/caldav-sync/thunderbird/cal1"
    assert "Thunderbird calendar event" in (vdir / "tb1@test.ics").read_text()


def test_end_to_end_sync_evolution_profile(caldav_calendar, radicale_server, tmp_path,
                                           capsys):
    client, url = caldav_calendar
    path = urllib.parse.urlsplit(url).path
    port = urllib.parse.urlsplit(radicale_server["url"]).port
    home = tmp_path / "home"
    sources = home / ".config/evolution/sources"
    sources.mkdir(parents=True)
    (sources / "cal1.source").write_text(
        "[Data Source]\nDisplayName=Work Calendar\nEnabled=true\n\n"
        "[Authentication]\nMethod=plain/password\nHost=127.0.0.1\nPort=%d\nUser=\n"
        "Protocol=http\n\n[Security]\nSecure=false\n\n"
        "[CalDAV]\nRelativeUri=%s\nBackendName=caldav\n\n"
        "[Calendar]\nBackendName=caldav\n" % (port, path))
    client.create_event(make_ics("ev1@test", "Evolution calendar event"))

    assert cs.main(["profiles", "--home", str(home), "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [p["name"] for p in listed] == ["evolution:Work Calendar"]
    assert listed[0]["url"] == url

    assert cs.main(["sync", "--profile", "evolution:Work Calendar",
                    "--home", str(home), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)[0]
    assert report["pulled_create"] == 1
    vdir = home / ".local/share/caldav-sync/evolution/cal1"
    assert "Evolution calendar event" in (vdir / "ev1@test.ics").read_text()


def test_end_to_end_conflict_policy_and_dry_run_against_radicale(caldav_calendar,
                                                                 tmp_path):
    client, _url = caldav_calendar
    vdir = tmp_path / "vdir"
    vdir.mkdir()
    href, etag = client.create_event(make_ics("ev1@test", "Base", stamp="20261227T000000Z"))
    sync(vdir, client)

    (vdir / "ev1@test.ics").write_text(make_ics("ev1@test", "Local", stamp="20261228T000000Z"),
                                       newline="")
    client.update_event(href, make_ics("ev1@test", "Remote", stamp="20261229T000000Z"),
                        etag=etag)

    # dry-run reports the conflict and writes nothing
    before = (vdir / "ev1@test.ics").read_text()
    report = sync(vdir, client, dry_run=True)
    assert report["conflicts"] == 1
    assert (vdir / "ev1@test.ics").read_text() == before
    assert "SUMMARY:Remote" in client.get_event(href)[0]

    # conflict=local forces the local copy onto the server
    report = sync(vdir, client, conflict="local")
    assert report["conflicts"] == 1
    assert "SUMMARY:Local" in client.get_event(href)[0]
