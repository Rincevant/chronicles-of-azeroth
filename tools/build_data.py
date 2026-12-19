"""Builds the generated data files of Chronicles of Azeroth (ChroniquesAzeroth/Data/*.lua).

Three sources are combined:

* QuestieDB (GPL-3.0, https://github.com/Questie/QuestieDB): quest structure (zones, levels,
  prerequisites, chains), quest givers and recipe sources. Only identifiers and numbers are kept,
  plus the quest titles of its translations and English names, used when the client cannot
  provide a text. Questie (GPL-3.0, https://github.com/Questie/Questie), the addon it feeds,
  tells which quests Forever does not have, or not yet, and which belong to a world event.
* The game client tables of the targeted WoW Forever build, as published by wago.tools:
  recipes, instances, encounters, collectible identifiers, the loading screens of the
  instances and of the other tabs, and the localized strings the client API does not expose.
* Wowhead (https://www.wowhead.com/forever): the localized quest titles the QuestieDB
  translations lack, read from the JSON of its quest tooltips, and the rank each recipe is
  learned at when no client table gives it (trainers' recipes), read from the recipe list of
  each profession page through a browser of the user's, as is where an item that starts a
  quest comes from, when QuestieDB does not say, from the item's page.

Usage:
    python -I tools/build_data.py [--build 1.60.1.71427] [--cache DIR] [--questiedb DIR] [--questie DIR]
                                  [--wowhead-limit N] [--wowhead-browser http://localhost:9222]
                                  [--offline]

Downloads are cached in .cache/, which git ignores; delete it to refresh them. --offline builds
from the cache alone: nothing is downloaded, QuestieDB and Questie are read from the dumps a
previous run left in the cache, and what the cache lacks is reported and left out.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import random
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "ChroniquesAzeroth" / "Data"
DEFAULT_BUILD = "1.60.1.71427"
LOCALES = ("enUS", "frFR")
QUESTIEDB_REPO = "https://github.com/Questie/QuestieDB.git"
QUESTIE_REPO = "https://github.com/Questie/Questie.git"
WAGO_URL = "https://wago.tools/db2/{table}/csv?build={build}{locale}"
WAGO_FILE_URL = "https://wago.tools/api/casc/{file}?version={build}"
WAGO_FILE_SEARCH_URL = "https://wago.tools/api/files?search={path}&version={build}"
# Quest tooltip of Wowhead; data environment 16 is WoW Forever.
WOWHEAD_TOOLTIP_URL = "https://nether.wowhead.com/tooltip/quest/{quest}?dataEnv=16&locale={locale}"
WOWHEAD_ITEM_TOOLTIP_URL = "https://nether.wowhead.com/tooltip/item/{item}?dataEnv=16&locale={locale}"
# Wowhead locale number of each locale whose quest titles are read there.
WOWHEAD_LOCALES = {"frFR": 2}

# Client tables read by the builder. Localized tables are also fetched for every locale.
TABLES = ("QuestV2", "AreaTable", "Map", "LoadingScreens", "ChrRaces", "ChrClasses", "QuestSort",
          "SkillLine", "SkillLineAbility", "SpellReagents", "SpellEffect", "ItemEffect",
          "ItemXItemEffect", "DungeonEncounter", "Mount", "BattlePetSpecies", "Toy",
          "TransmogSet", "CharTitles", "TalentTab", "ItemSparse")
LOCALIZED_TABLES = ("AreaTable", "UiMap", "QuestSort", "SkillLine", "DungeonEncounter", "Toy", "ItemSparse")

# Quest flags (cmangos quest_template conventions used by QuestieDB).
QUEST_FLAG_DAILY = 0x1000
QUEST_FLAG_WEEKLY = 0x8000
SPECIAL_FLAG_REPEATABLE = 0x1
SPECIAL_FLAG_EVENT = 0x2

# Flags written into the generated quest rows; keep in sync with Core/Constants.lua.
FLAG_REPEATABLE = 1
FLAG_DAILY = 2
FLAG_WEEKLY = 4
FLAG_EVENT = 8
FLAG_BREADCRUMB = 16

# Spell effects.
EFFECT_CREATE_ITEM = "24"
EFFECT_LEARN_SPELL = "36"

# Skill line categories: 11 = professions, 9 = secondary skills (only the crafting ones are kept).
SECONDARY_PROFESSIONS = {129: "secondary", 185: "secondary", 356: "secondary"}
GATHERING_PROFESSIONS = {182, 186, 393}

# Map instance types.
INSTANCE_DUNGEON = 1
INSTANCE_RAID = 2
INSTANCE_PVP = 3

# Continent groups of the quest zones; keep in sync with Core/Constants.lua.
CONTINENT_EASTERN_KINGDOMS = 0
CONTINENT_KALIMDOR = 1
CONTINENT_BATTLEGROUNDS = 2
CONTINENT_OTHER = 3
CONTINENT_CATEGORIES = 4
TRANSIT_EASTERN_KINGDOMS = {369}

# Quests shown in the zone where they are played rather than under their category, when the
# category would hold them alone: quest -> area.
QUEST_ZONE_FIXES = {
    97979: 141,  # The Goddess Provides, the only quest of the Night Elf sort, played in Teldrassil
}

# Loading screens standing for the instances whose own screen the client does not ship (the
# Season of Discovery ones), all of places of the Forever world: the screen of another map,
# or a client file with the original framed layout. Each differs from the others of its list.
INSTANCE_SCREENS = {
    2784: 489,    # Demon Fall Canyon: Warsong Gulch, in Ashenvale as well
    2875: "interface/glues/loadingscreens/loadscreenkarazhan.blp",  # Karazhan Crypts: Karazhan
    2789: 0,      # The Tainted Scar: the Eastern Kingdoms, around the Blasted Lands
    2791: 37,     # Storm Cliffs: Azshara Crater
    2804: 349,    # The Crystal Vale: Maraudon, its crystal caverns
    2832: 43,     # Nightmare Grove: Wailing Caverns, the first nightmare
    2856: 189,    # Scarlet Enclave: Scarlet Monastery
}

# Maps whose loading screen stands for each kind of collection on the collections tab.
COLLECTION_SCREENS = {
    "mounts": 529,   # Arathi Basin, its stables
    "pets": 43,      # Wailing Caverns
    "toys": 37,      # Azshara Crater
    "sets": 409,     # Molten Core, home of the first tier sets
    "titles": 531,   # Temple of Ahn'Qiraj, the Scarab Lord
}

# Name markers of client rows that are not real content. They are tags, never plain words:
# real quests are named "Test of Lore" or "The Greatest Race of Hunters".
JUNK_MARKERS = ("[DEPRECATED]", "<UNUSED>", "<NYI>", "<TXT>", "<TEST>", "[PH]", "<DO NOT USE>",
                "REUSE", "[DNT]", "UNUSED", "DEPRECATED", "<CHANGE TO GOSSIP>", "ZZOLD", "zzOLD",
                "nothing to see here", "<unused>")
# A quest that can be done again has no completion bit, so the client's QuestV2 table, which
# lists the quests the server remembers as completed, mostly leaves it out.
REPEATING_FLAGS = FLAG_REPEATABLE | FLAG_DAILY | FLAG_WEEKLY

MAX_SOURCES_PER_KIND = 6


def log(message: str) -> None:
    print(f"[build_data] {message}", flush=True)


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------

# Set by --offline: no request leaves the machine, the cache is the only source.
OFFLINE = False
USER_AGENT = "chronicles-of-azeroth-build/1.0"


class OfflineError(Exception):
    """A download was needed while building offline."""


def download(url: str, target: Path) -> None:
    if OFFLINE:
        raise OfflineError(f"{target.name} is not in the cache")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response, open(target, "wb") as out:
        shutil.copyfileobj(response, out)


def fetch_tables(cache: Path, build: str) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    wanted = [(t, None) for t in TABLES] + [(t, loc) for t in LOCALIZED_TABLES for loc in LOCALES]
    for table, locale in wanted:
        target = cache / (f"{table}.{locale}.csv" if locale else f"{table}.csv")
        if target.exists() and target.stat().st_size > 0:
            continue
        log(f"downloading {target.name}")
        download(WAGO_URL.format(table=table, build=build, locale=f"&locale={locale}" if locale else ""), target)


class ShippedFiles:
    """Tells whether the client build ships a file. The tables reference artwork of content
    the Forever client does not include; such a file is empty in its storage and the game
    draws it as a solid green texture. Answers are cached in files.json, and the file ids of
    client paths in paths.json."""

    def __init__(self, cache: Path, build: str):
        self.build = build
        self.path = cache / "files.json"
        self.known = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        self.paths_file = cache / "paths.json"
        self.paths = json.loads(self.paths_file.read_text(encoding="utf-8")) if self.paths_file.exists() else {}

    def file_id(self, path: str) -> int:
        """File id of a client path such as interface/talentframe/magefire-topleft.blp, or 0
        when no file has that path."""
        path = path.lower()
        if path not in self.paths:
            if OFFLINE:
                log(f"WARNING: offline, file id of {path} unknown")
                return 0
            url = WAGO_FILE_SEARCH_URL.format(path=urllib.parse.quote(path), build=self.build)
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=120) as response:
                found = json.loads(response.read())
            self.paths[path] = next((int(k) for k, v in (found or {}).items() if v.lower() == path), 0)
            self.paths_file.write_text(json.dumps(self.paths, indent=0, sort_keys=True), encoding="utf-8")
        return self.paths[path]

    def _probe(self, file_id: int) -> bool:
        if OFFLINE:
            log(f"WARNING: offline, client file {file_id} not checked: taken as missing")
            return False
        url = WAGO_FILE_URL.format(file=file_id, build=self.build)
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=120) as response:
            return len(response.read(1)) > 0

    def _save(self) -> None:
        self.path.write_text(json.dumps(self.known, indent=0, sort_keys=True), encoding="utf-8")

    def __call__(self, file_id: int) -> bool:
        key = str(file_id)
        if key not in self.known:
            self.known[key] = self._probe(file_id)
            self._save()
        return self.known[key]


class WowheadRanks:
    """Rank each recipe of a profession is learned at, as Wowhead lists it on the profession's
    page ("learnedat"). Those pages answer browsers only: a browser of the user's, started with
    a remote debugging port, reads them at `browser_url`, one page per profession, with a pause
    between two pages. Answers are cached in wowhead.ranks.json; without a browser, only the
    cache is used. Any page that does not list recipes stops the reading."""

    MIN_DELAY_SECONDS, MAX_DELAY_SECONDS = 10.0, 15.0
    PAGE_URL = "https://www.wowhead.com/forever/skill={skill}"

    def __init__(self, cache: Path, browser_url: str | None = None):
        self.browser_url = browser_url
        self.path = cache / "wowhead.ranks.json"
        self.known = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}

    def fetch(self, skill_lines) -> None:
        missing = [line for line in sorted(skill_lines) if str(line) not in self.known]
        if not missing or not self.browser_url:
            if missing:
                log(f"Wowhead ranks: {len(missing)} professions not read (no --wowhead-browser)")
            return
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            log("WARNING: Playwright is not installed: recipe ranks not read on Wowhead")
            return
        with sync_playwright() as playwright:
            context = playwright.chromium.connect_over_cdp(self.browser_url).contexts[0]
            for index, line in enumerate(missing):
                if index:
                    time.sleep(random.uniform(self.MIN_DELAY_SECONDS, self.MAX_DELAY_SECONDS))
                page = context.new_page()
                try:
                    page.goto(self.PAGE_URL.format(skill=line), wait_until="domcontentloaded", timeout=45000)
                    # A gathering profession's page lists no recipes; a page without any list
                    # at all is a refusal.
                    page.wait_for_function("() => window.g_listviews", timeout=30000)
                    ranks = page.evaluate("""() => Object.fromEntries(((window.g_listviews.recipes || {}).data || [])
                        .filter(r => r.id && r.learnedat > 0 && r.learnedat < 9999).map(r => [r.id, r.learnedat]))""")
                except Exception as error:  # a page without its recipe list: Wowhead turns the reader away
                    log(f"WARNING: Wowhead profession {line} gave no page ({error.__class__.__name__}); stopped")
                    break
                finally:
                    page.close()
                self.known[str(line)] = ranks
                self.path.write_text(json.dumps(self.known, indent=0, sort_keys=True), encoding="utf-8")
                log(f"Wowhead ranks: profession {line}, {len(ranks)} recipes")

    def get(self, skill_line: int, spell: int) -> int | None:
        return (self.known.get(str(skill_line)) or {}).get(str(spell))


class WowheadTitles:
    """Quest titles of a locale read on Wowhead, for the quests whose title the QuestieDB
    translations lack. Each title comes from the JSON of a quest tooltip, one request at a
    time with a random pause between two requests. Answers, including the quests Wowhead does
    not know, are cached after each request in wowhead.<locale>.json, so that a run goes on
    from where the previous one stopped. Any other answer means Wowhead is turning the reader
    away, or has changed: the run stops reading at once rather than insist."""

    class Refused(Exception):
        """Wowhead does not answer as expected: nothing more is read in this run."""

    MIN_DELAY_SECONDS, MAX_DELAY_SECONDS = 10.0, 15.0
    USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/149.0.0.0 Safari/537.36")

    def __init__(self, cache: Path, locale: str, limit: int | None = None):
        self.locale = locale
        self.limit = limit
        self.path = cache / f"wowhead.{locale}.json"
        self.known = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}

    def _save(self) -> None:
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.known, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
        temporary.replace(self.path)

    def _read(self, quest_id: int, locale: int) -> str | None:
        """Title of one quest, None when Wowhead does not know it; raises Refused otherwise."""
        return self.read_name(WOWHEAD_TOOLTIP_URL.format(quest=quest_id, locale=locale))

    @classmethod
    def read_name(cls, url: str) -> str | None:
        """Name a Wowhead tooltip gives, None when Wowhead does not know the entity; raises
        Refused for any other answer."""
        request = urllib.request.Request(url, headers={"User-Agent": cls.USER_AGENT, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                status, body = response.status, response.read()
        except urllib.error.HTTPError as error:
            status, body = error.code, error.read()
        except OSError as error:
            raise WowheadTitles.Refused(f"{error.__class__.__name__}: {error}") from error
        try:
            answer = json.loads(body)
        except ValueError:
            raise WowheadTitles.Refused(f"HTTP {status}, not JSON: {body[:80]!r}") from None
        if status == 404 and answer.get("error") == "Entity not found":
            return None
        title = answer.get("name") if status == 200 else None
        if not isinstance(title, str) or not title.strip():
            raise WowheadTitles.Refused(f"HTTP {status}: {str(answer)[:80]}")
        # Wowhead writes French punctuation with no-break spaces.
        return title.replace(" ", " ").strip()

    def fetch(self, quest_ids) -> None:
        missing = sorted({q for q in quest_ids if str(q) not in self.known})
        if OFFLINE:
            if missing:
                log(f"Wowhead {self.locale}: offline, {len(missing)} quest titles not read")
            return
        if self.limit is not None:
            missing = missing[:self.limit]
        locale = WOWHEAD_LOCALES.get(self.locale)
        if not missing or locale is None:
            return
        log(f"reading {len(missing)} {self.locale} quest titles on Wowhead (about "
            f"{len(missing) * (self.MIN_DELAY_SECONDS + self.MAX_DELAY_SECONDS) / 2 / 60:.0f} minutes)")
        read = 0
        for index, quest_id in enumerate(missing):
            if index:
                time.sleep(random.uniform(self.MIN_DELAY_SECONDS, self.MAX_DELAY_SECONDS))
            try:
                self.known[str(quest_id)] = self._read(quest_id, locale)
            except WowheadTitles.Refused as error:
                log(f"WARNING: Wowhead refused quest {quest_id} ({error}); stopped after {read} quests, "
                    "the next run goes on")
                break
            self._save()
            read += 1
            if read % 50 == 0:
                log(f"Wowhead {self.locale}: {read} of {len(missing)} quests read")
        found = sum(1 for q in missing if self.known.get(str(q)))
        log(f"Wowhead {self.locale}: {found} quest titles found, {sum(1 for q in missing if str(q) not in self.known)} left to read")

    def get(self, quest_id: int) -> str | None:
        """Cached title in the spelling of the game: Wowhead puts an untranslated title
        between brackets, and writes the apostrophe as a typographic one."""
        title = self.known.get(str(quest_id))
        if not title or (title.startswith("[") and title.endswith("]")):
            return None
        return title.replace("\u2019", "'")


class WowheadItems:
    """Items the client's ItemSparse table leaves out. Most are items Forever does not serve,
    but the server also sends some to the client itself, at login: Wowhead's item tooltips for
    Forever tell them apart, and give their names, which the client then lacks. One request at
    a time, with a pause between two; answers are cached in wowhead.items.json, and the reading
    stops at the first unexpected answer. An item not checked yet is taken as served."""

    def __init__(self, cache: Path):
        self.client = {to_int(r["ID"]) for r in read_table(cache, "ItemSparse")}
        self.path = cache / "wowhead.items.json"
        self.known = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}

    def _save(self) -> None:
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.known, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
        temporary.replace(self.path)

    def fetch(self, item_ids) -> None:
        missing = sorted({i for i in item_ids if i and i not in self.client and str(i) not in self.known})
        if not missing:
            return
        if OFFLINE:
            log(f"Wowhead items: offline, {len(missing)} items not checked")
            return
        delays = (WowheadTitles.MIN_DELAY_SECONDS, WowheadTitles.MAX_DELAY_SECONDS)
        log(f"checking {len(missing)} items the client lacks on Wowhead (up to "
            f"{len(missing) * sum(delays) / 60:.0f} minutes)")
        checked = 0
        for index, item in enumerate(missing):
            try:
                if index:
                    time.sleep(random.uniform(*delays))
                english = WowheadTitles.read_name(WOWHEAD_ITEM_TOOLTIP_URL.format(item=item, locale=0))
                names = None
                if english:
                    names = {"enUS": english}
                    for locale, number in WOWHEAD_LOCALES.items():
                        time.sleep(random.uniform(*delays))
                        names[locale] = WowheadTitles.read_name(WOWHEAD_ITEM_TOOLTIP_URL.format(item=item, locale=number))
            except WowheadTitles.Refused as error:
                log(f"WARNING: Wowhead refused item {item} ({error}); stopped after {checked} items, the next run goes on")
                break
            self.known[str(item)] = names
            self._save()
            checked += 1
            if checked % 50 == 0:
                log(f"Wowhead items: {checked} of {len(missing)} checked")
        log(f"Wowhead items: {sum(1 for i in missing if self.known.get(str(i)))} served, "
            f"{sum(1 for i in missing if str(i) in self.known and self.known[str(i)] is None)} unknown, "
            f"{sum(1 for i in missing if str(i) not in self.known)} left to check")

    def served(self, item: int) -> bool:
        return item in self.client or self.known.get(str(item), {}) is not None

    def name(self, item: int, locale: str) -> str | None:
        names = self.known.get(str(item))
        name = names and names.get(locale)
        return name.replace("\u2019", "'") if name else None


class WowheadItemSources:
    """Where an item that starts a quest comes from, when QuestieDB does not say: the lists of
    its Wowhead page (dropped by, sold by, contained in an object or another item, reward of a
    quest). Those pages answer browsers only: a browser of the user's, started with a remote
    debugging port, reads them at `browser_url`, one page at a time with a pause between two.
    Answers, empty ones included, are cached in wowhead.sources.json; without a browser, only
    the cache is used. The reading stops at the first page without its lists."""

    PAGE_URL = "https://www.wowhead.com/forever/item={item}"
    # Lists of the page, by the key of the source in the generated data.
    LISTS = {"npcDrops": "dropped-by", "vendors": "sold-by", "objectDrops": "contained-in-object",
             "itemDrops": "contained-in-item", "questRewards": "reward-from-q"}

    def __init__(self, cache: Path, browser_url: str | None = None):
        self.browser_url = browser_url
        self.path = cache / "wowhead.sources.json"
        self.known = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}

    def fetch(self, item_ids) -> None:
        missing = sorted(i for i in set(item_ids) if str(i) not in self.known)
        if not missing:
            return
        if OFFLINE or not self.browser_url:
            log(f"Wowhead item sources: {len(missing)} items not read (offline or no --wowhead-browser)")
            return
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            log("WARNING: Playwright is not installed: item sources not read on Wowhead")
            return
        log(f"reading the sources of {len(missing)} items on Wowhead")
        with sync_playwright() as playwright:
            context = playwright.chromium.connect_over_cdp(self.browser_url).contexts[0]
            page = context.new_page()
            try:
                for index, item in enumerate(missing):
                    if index:
                        time.sleep(random.uniform(WowheadTitles.MIN_DELAY_SECONDS, WowheadTitles.MAX_DELAY_SECONDS))
                    try:
                        page.goto(self.PAGE_URL.format(item=item), wait_until="domcontentloaded", timeout=45000)
                        page.wait_for_function("() => window.g_listviews", timeout=30000)
                        lists = page.evaluate("""() => Object.fromEntries(Object.entries(window.g_listviews)
                            .map(([key, list]) => [key, (list.data || []).map(entry => entry.id)]))""")
                    except Exception as error:  # a page without its lists: Wowhead turns the reader away
                        log(f"WARNING: Wowhead item {item} gave no page ({error.__class__.__name__}); stopped")
                        break
                    self.known[str(item)] = {key: lists[name] for key, name in self.LISTS.items() if lists.get(name)}
                    self.path.write_text(json.dumps(self.known, indent=0, sort_keys=True), encoding="utf-8")
            finally:
                page.close()
        log(f"Wowhead item sources: {sum(1 for i in missing if self.known.get(str(i)))} of {len(missing)} found")

    def get(self, item_id: int) -> dict:
        return self.known.get(str(item_id)) or {}


def read_table(cache: Path, table: str, locale: str | None = None) -> list[dict[str, str]]:
    path = cache / (f"{table}.{locale}.csv" if locale else f"{table}.csv")
    with open(path, encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def questie_lua(questiedb: Path) -> Path:
    binaries = questiedb / "tools" / "lua-binary"
    if platform.system() == "Windows":
        return binaries / "lua.exe"
    return binaries / "linux-x64" / "lua"


def load_questie(questiedb: Path, cache: Path) -> dict:
    dump = cache / "questie.json"
    if OFFLINE:
        if not dump.exists():
            raise OfflineError("questie.json is not in the cache: run once online first")
        log("reading QuestieDB from the cached dump")
        with open(dump, encoding="utf-8") as handle:
            return json.load(handle)
    if not questiedb.exists():
        log(f"cloning QuestieDB into {questiedb}")
        subprocess.run(["git", "clone", "--depth", "1", QUESTIEDB_REPO, str(questiedb)], check=True)
    lua = questie_lua(questiedb)
    log("exporting the combined Forever databases")
    subprocess.run([str(lua), "tools/export-forever.lua", "--include-authored"], cwd=questiedb, check=True)
    translated = [locale for locale in LOCALES if locale != "enUS"]
    subprocess.run([str(lua), str(ROOT / "tools" / "questie_dump.lua"), str(questiedb), str(dump), *translated], check=True)
    with open(dump, encoding="utf-8") as handle:
        return json.load(handle)


class QuestieHidden:
    """What Questie hides on Forever, read by running its correction files as it runs them
    there (tools/questie_hidden.lua): the quests Forever does not have, or not in its current
    phase, and the world events whose quests it shows only while the event is on."""

    def __init__(self, questie: Path, cache: Path, lua: Path):
        dump = cache / "questie.hidden.txt"
        if OFFLINE:
            if not dump.exists():
                raise OfflineError("questie.hidden.txt is not in the cache: run once online first")
            log("reading Questie's hidden quests from the cache")
        else:
            if not questie.exists():
                log(f"cloning the corrections of Questie into {questie}")
                subprocess.run(["git", "clone", "--depth", "1", "--filter=blob:none", "--sparse", QUESTIE_REPO,
                                str(questie)], check=True)
                subprocess.run(["git", "-C", str(questie), "sparse-checkout", "set", "Database/Corrections"],
                               check=True)
            subprocess.run([str(lua), str(ROOT / "tools" / "questie_hidden.lua"), str(questie), str(dump)], check=True)
        self.hidden: set[int] = set()
        self.events: dict[str, list[str] | None] = {}  # name -> [start D/M, H:M, end D/M, H:M] or None
        self.lunar: dict[str, list[str]] = {}  # two-digit year -> dates of the Lunar Festival
        self.event_quests: dict[int, tuple[str, list[str]]] = {}  # quest -> (event, its own dates)
        for line in dump.read_text(encoding="utf-8").splitlines():
            kind, *fields = line.split("\t")
            if kind == "hidden":
                self.hidden.add(int(fields[0]))
            elif kind == "event":
                self.events[fields[0]] = fields[1:] or None
            elif kind == "lunar":
                self.lunar[fields[0]] = fields[1:]
            elif kind == "quest":
                self.event_quests[int(fields[0])] = (fields[1], [f for f in fields[2:] if f])
        if not self.hidden:
            raise ValueError(f"{dump.name} names no hidden quest: the files of Questie changed")
        if self.lunar:
            self.events["Lunar Festival"] = None
        log(f"Questie hides {len(self.hidden)} quests on Forever; world events: {', '.join(sorted(self.events))}")

    def shown_during_event(self, quest_id: int) -> bool:
        """True for a quest Questie hides outside its world event and shows during it."""
        event = self.event_quests.get(quest_id)
        return event is not None and event[0] in self.events

    def left_out(self) -> set[int]:
        """The quests Forever never offers: hidden, and not brought back by an event."""
        return {q for q in self.hidden if not self.shown_during_event(q)}


def event_dates(fields: list[str]) -> list[int]:
    """[start day, month, hour, minute, end day, month, hour, minute] from Questie's
    "D/M", "H:M", "D/M", "H:M"."""
    values = []
    for date, clock in ((fields[0], fields[1]), (fields[2], fields[3])):
        values += [int(x) for x in date.split("/")] + [int(x) for x in clock.split(":")]
    return values


def build_events(hidden: QuestieHidden, quests: dict) -> dict:
    """The world events of Forever and the quests shown only while their event is on: the dates
    of every year, the Lunar Festival's of each year, and the events that come back every month
    (the Darkmoon Faire), whose dates the addon works out."""
    dates, monthly = {}, {}
    for name, fields in hidden.events.items():
        if fields:
            dates[name] = event_dates(fields)
        elif name != "Lunar Festival":
            monthly[name] = True
    lunar = {int(year): event_dates(fields) for year, fields in hidden.lunar.items()}
    event_quests = {}
    for quest_id in sorted(quests):
        if quest_id in hidden.hidden and hidden.shown_during_event(quest_id):
            name, own = hidden.event_quests[quest_id]
            # A quest of an event may have its own days within the event, every hour of them.
            event_quests[quest_id] = name if not own else [name, *event_dates(
                [own[0], own[2] if len(own) > 2 else "0:00", own[1], own[3] if len(own) > 3 else "23:59"])]
    log(f"world events: {len(event_quests)} quests shown only during their event")
    return {"dates": dates, "lunar": lunar, "monthly": monthly, "quests": event_quests}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def to_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def is_junk(name: str | None) -> bool:
    if not name:
        return True
    return any(marker.lower() in name.lower() for marker in JUNK_MARKERS)


def lua_string(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "")
    return f'"{escaped}"'


def lua_value(value) -> str:
    """Serializes numbers, strings, lists (arrays) and dicts (keyed tables) as compact Lua."""
    if value is None:
        return "nil"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(round(value, 2))
    if isinstance(value, str):
        return lua_string(value)
    if isinstance(value, (list, tuple)):
        # Trailing nils are dropped; inner nils stay positional.
        items = list(value)
        while items and items[-1] is None:
            items.pop()
        return "{" + ",".join(lua_value(v) for v in items) + "}"
    if isinstance(value, dict):
        parts = []
        for key in sorted(value, key=lambda k: (isinstance(k, str), k)):
            if isinstance(key, int):
                parts.append(f"[{key}]={lua_value(value[key])}")
            elif key.isidentifier():
                parts.append(f"{key}={lua_value(value[key])}")
            else:
                parts.append(f"[{lua_string(key)}]={lua_value(value[key])}")
        return "{" + ",".join(parts) + "}"
    raise TypeError(f"cannot serialize {type(value)}")


def write_lua(name: str, header: str, assignments: list[tuple[str, object]], build: str) -> None:
    """Writes one data file; each assignment becomes `ns.Data.<key> = <value>`, one row per line for maps."""
    lines = [
        "-- Generated by tools/build_data.py. Do not edit by hand.",
        f"-- Client build: {build}.",
        f"-- {header}",
        "local _, ns = ...",
        "ns.Data = ns.Data or {}",
        "",
    ]
    for key, value in assignments:
        if isinstance(value, dict) and value and all(isinstance(k, int) for k in value):
            lines.append(f"ns.Data.{key} = {{")
            for row_key in sorted(value):
                lines.append(f"[{row_key}]={lua_value(value[row_key])},")
            lines.append("}")
        else:
            lines.append(f"ns.Data.{key} = {lua_value(value)}")
    (DATA_DIR / name).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    log(f"wrote Data/{name}")


# ---------------------------------------------------------------------------
# Game world
# ---------------------------------------------------------------------------

class World:
    """Areas, maps and instances of the client, used to place quests."""

    def __init__(self, cache: Path, questie: dict, shipped: ShippedFiles):
        self.cache = cache
        self.shipped = shipped
        self.framed: set[int] = set()
        self.areas = {to_int(r["ID"]): r for r in read_table(cache, "AreaTable")}
        self.maps = {to_int(r["ID"]): r for r in read_table(cache, "Map")}
        self.loading = {to_int(r["ID"]): r for r in read_table(cache, "LoadingScreens")}
        self.sub_to_parent = {to_int(k): to_int(v) for k, v in questie["subZoneToParent"].items()}
        self.area_to_ui_map = {to_int(k): to_int(v) for k, v in questie["areaToUiMap"].items()}
        # Instance maps own an area; QuestieDB lists alternative areas used by dungeon quests.
        # A map that names no area (Zul'Farrak, Razorfen Kraul on Forever) owns the top-level
        # area of its own that bears its name.
        self.area_to_instance = {}
        self.instance_area = {}
        named = {(to_int(r["ContinentID"]), r["AreaName_lang"]): area for area, r in self.areas.items()
                 if not to_int(r["ParentAreaID"])}
        for map_id, row in self.maps.items():
            if to_int(row["InstanceType"]) not in (INSTANCE_DUNGEON, INSTANCE_RAID):
                continue
            area = to_int(row["AreaTableID"]) or named.get((map_id, row["MapName_lang"]))
            if area:
                self.area_to_instance[area] = map_id
                self.instance_area[map_id] = area
        for area, alternatives in questie.get("dungeonAreas", {}).items():
            instance = self.area_to_instance.get(to_int(area))
            if instance:
                for alternative in alternatives:
                    self.area_to_instance.setdefault(to_int(alternative), instance)

    def instance_of(self, area_id: int) -> int | None:
        """Returns the instance map that owns an area, climbing through its parents."""
        seen = set()
        current = area_id
        while current and current not in seen:
            seen.add(current)
            if current in self.area_to_instance:
                return self.area_to_instance[current]
            map_id = self.map_of(current)
            if self.instance_type(map_id) in (INSTANCE_DUNGEON, INSTANCE_RAID):
                return map_id
            parent = self.sub_to_parent.get(current)
            if not parent:
                row = self.areas.get(current)
                parent = to_int(row["ParentAreaID"]) if row else 0
            current = parent
        return None

    def continent_of(self, area_id: int) -> int:
        """Continent group of a zone: 0 = Eastern Kingdoms, 1 = Kalimdor, 2 = battlegrounds, 3 = other lands."""
        map_id = self.map_of(area_id)
        if map_id in (0, 1):
            return map_id
        kind = self.instance_type(map_id)
        if kind == INSTANCE_PVP:
            return CONTINENT_BATTLEGROUNDS
        row = self.maps.get(map_id)
        parent = to_int(row["ParentMapID"], -1) if row else -1
        if parent in (0, 1):
            return parent
        # Transit maps (the Deeprun Tram) belong to the continent their entrance is on.
        return CONTINENT_EASTERN_KINGDOMS if map_id in TRANSIT_EASTERN_KINGDOMS else CONTINENT_OTHER

    def top_area(self, area_id: int) -> int:
        """Climbs from a sub-zone to the zone that owns it."""
        seen = set()
        current = area_id
        while current not in seen:
            seen.add(current)
            parent = self.sub_to_parent.get(current)
            if not parent:
                row = self.areas.get(current)
                parent = to_int(row["ParentAreaID"]) if row else 0
            if not parent or parent == current:
                return current
            current = parent
        return current

    def map_of(self, area_id: int) -> int | None:
        row = self.areas.get(area_id)
        return to_int(row["ContinentID"]) if row else None

    def instance_type(self, map_id: int | None) -> int:
        row = self.maps.get(map_id) if map_id is not None else None
        return to_int(row["InstanceType"]) if row else 0

    def own_map(self, area_id: int) -> int | None:
        """Map that an area is the whole of, such as the Deeprun Tram."""
        row = self.areas.get(area_id)
        map_id = to_int(row["ContinentID"]) if row else None
        map_row = self.maps.get(map_id)
        return map_id if map_row and to_int(map_row["AreaTableID"]) == area_id else None

    def is_place(self, area_id: int, ui_map: int | None) -> bool:
        """False for an area that only names a set of quests: it has no map and no
        exploration bit, so no player can stand in it."""
        row = self.areas.get(area_id)
        return bool(ui_map) or self.own_map(area_id) is not None or bool(row and to_int(row["AreaBit"]) > 0)

    def loading_screen(self, map_id: int) -> int:
        """Loading screen of a map. The images of the original client (the narrow screen
        column) are framed: 4:3, with a parchment band and the game logo at the top and a band
        at the bottom; they are recorded in `framed`."""
        row = self.maps.get(map_id)
        screen = self.loading.get(to_int(row["LoadingScreenID"])) if row else None
        if not screen:
            return 0
        for column in ("MainImageFileDataID", "WideScreen169FileDataID", "WideScreenFileDataID", "NarrowScreenFileDataID"):
            file_id = to_int(screen.get(column))
            if file_id and self.shipped(file_id):
                if column == "NarrowScreenFileDataID":
                    self.framed.add(file_id)
                return file_id
        return 0

    def screen_art(self, file_id: int) -> dict:
        """Data fields of a loading screen shown as artwork."""
        return {"art": file_id, "artFramed": True} if file_id in self.framed else {"art": file_id}


# ---------------------------------------------------------------------------
# Quests
# ---------------------------------------------------------------------------

def quest_flags(q: dict) -> int:
    flags = 0
    special = to_int(q.get("specialFlags"))
    quest = to_int(q.get("questFlags"))
    if special & SPECIAL_FLAG_REPEATABLE:
        flags |= FLAG_REPEATABLE
    if quest & QUEST_FLAG_DAILY:
        flags |= FLAG_DAILY
    if quest & QUEST_FLAG_WEEKLY:
        flags |= FLAG_WEEKLY
    if special & SPECIAL_FLAG_EVENT:
        flags |= FLAG_EVENT
    if q.get("breadcrumbForQuestId"):
        flags |= FLAG_BREADCRUMB
    return flags


def first_of(entries, index: int) -> int | None:
    """startedBy/finishedBy hold {npcs, objects, items}; returns the first id of one kind. The
    dump writes the list as an object keyed by position ("3") when its first kinds are empty."""
    if isinstance(entries, dict):
        group = entries.get(str(index + 1))
    elif isinstance(entries, list) and len(entries) > index:
        group = entries[index]
    else:
        return None
    if isinstance(group, list) and group:
        return to_int(group[0])
    return None


def giver_of(entries) -> list | None:
    """Encodes the first giver as {kind, id}: 1 = NPC, 2 = object, 3 = item."""
    for index, kind in ((0, 1), (1, 2), (2, 3)):
        found = first_of(entries, index)
        if found:
            return [kind, found]
    return None


def build_quests(world: World, questie: dict, valid_ids: set[int], hidden: set[int]) -> tuple[dict, dict, dict, dict]:
    """Returns (quests, zones, instance quests, referenced entities)."""
    npcs, objects = questie["npcs"], questie["objects"]
    quests: dict[int, list] = {}
    placement: dict[int, tuple[str, int]] = {}  # quest -> ("zone", areaId) | ("sort", sortId) | ("instance", mapId)
    skipped = defaultdict(int)

    for key, q in questie["quests"].items():
        quest_id = to_int(key)
        if quest_id not in valid_ids and not quest_flags(q) & REPEATING_FLAGS:
            skipped["absent from the client"] += 1
            continue
        if quest_id in hidden:
            skipped["hidden by Questie on Forever"] += 1
            continue
        if is_junk(q.get("name")):
            skipped["placeholder name"] += 1
            continue
        zone = QUEST_ZONE_FIXES.get(quest_id, to_int(q.get("zoneOrSort")))
        if zone == 0:
            giver = first_of(q.get("startedBy"), 0)
            entity = npcs.get(str(giver)) if giver else None
            zone = to_int(entity.get("zoneID")) if entity else 0
        if zone > 0:
            instance = world.instance_of(zone)
            if instance is not None:
                placement[quest_id] = ("instance", instance)
            else:
                placement[quest_id] = ("zone", world.top_area(zone))
        elif zone < 0:
            placement[quest_id] = ("sort", -zone)
        else:
            placement[quest_id] = ("sort", 0)

        skill = q.get("requiredSkill")
        quests[quest_id] = [
            0,  # 1: placement key, filled below
            to_int(q.get("requiredLevel")),
            to_int(q.get("questLevel")),
            to_int(q.get("requiredRaces")),
            to_int(q.get("requiredClasses")),
            quest_flags(q),
            [to_int(x) for x in q.get("preQuestGroup") or []] or None,
            [to_int(x) for x in q.get("preQuestSingle") or []] or None,
            [to_int(x) for x in q.get("exclusiveTo") or []] or None,
            to_int(q.get("nextQuestInChain")) or None,
            to_int(q.get("xp")) or None,
            giver_of(q.get("startedBy")),
            giver_of(q.get("finishedBy")),
            [to_int(skill[0]), to_int(skill[1])] if isinstance(skill, list) and len(skill) >= 2 else None,
            [[to_int(r[0]), to_int(r[1])] for r in q.get("reputationReward") or [] if isinstance(r, list) and len(r) >= 2] or None,
            to_int(q.get("breadcrumbForQuestId")) or None,
            q.get("name"),
        ]

    # Drop references to quests absent from the client or from Forever: they can never be
    # completed. Quests that exist in the client but are not displayed (placeholder names) stay
    # as prerequisites, since the server may still flag them completed.
    known = (valid_ids - hidden) | set(quests)
    for row in quests.values():
        for index in (6, 7, 8):
            if row[index]:
                row[index] = [x for x in row[index] if x in known] or None
        if row[9] and row[9] not in quests:
            row[9] = None
        if row[15] and row[15] not in quests:
            row[15] = None

    for reason, count in sorted(skipped.items()):
        log(f"quests skipped ({reason}): {count}")

    zones: dict[int, dict] = {}
    sorts: dict[int, dict] = {}
    instances: dict[int, list[int]] = defaultdict(list)
    for quest_id, (kind, key) in placement.items():
        if quest_id not in quests:
            continue
        if kind == "zone":
            zones.setdefault(key, {"quests": []})["quests"].append(quest_id)
            quests[quest_id][0] = key
        elif kind == "sort":
            sorts.setdefault(key, {"quests": []})["quests"].append(quest_id)
            quests[quest_id][0] = -key
        else:
            instances[key].append(quest_id)
            quests[quest_id][0] = to_int(world.maps[key]["AreaTableID"])

    def describe(quest_ids: list[int]) -> dict:
        levels = [quests[q][2] for q in quest_ids if quests[q][2] > 0]
        return {"chains": build_chains(quest_ids, quests),
                "levels": [min(levels), max(levels)] if levels else None}

    ui_maps = {area_id: world.area_to_ui_map.get(area_id) or None for area_id in zones}
    zone_rows = {}
    for area_id, entry in zones.items():
        ui_map = ui_maps[area_id]
        row = {"continent": world.continent_of(area_id), "uiMap": ui_map, **describe(entry["quests"])}
        if not world.is_place(area_id, ui_map):
            row["continent"] = CONTINENT_CATEGORIES
        zone_rows[area_id] = row
    log(f"label areas listed as categories: {[a for a, r in zone_rows.items() if r['continent'] == CONTINENT_CATEGORIES]}")
    sort_rows = {sort_id: describe(entry["quests"]) for sort_id, entry in sorts.items()}

    referenced = {"npcs": set(), "objects": set(), "items": set()}
    for row in quests.values():
        for giver in (row[11], row[12]):
            if giver:
                referenced[("npcs", "objects", "items")[giver[0] - 1]].add(giver[1])
    log(f"quests: {len(quests)} in {len(zone_rows)} zones, {len(sort_rows)} categories, {len(instances)} instances")
    return quests, zone_rows, sort_rows, {"instances": dict(instances), "referenced": referenced}


QUEST_CRAFT_INDEX = 17  # Core/Constants.lua Quest.CRAFT, one-based 18


def link_crafting_orders(quests: dict, zones: dict, questie: dict, professions: dict) -> None:
    """Links to a profession the quests of the areas that only name quests (the crafting
    orders of the craftsman's writs): a quest asking for an item that a recipe creates needs
    the profession of that recipe. Elsewhere such items can be bought, so no link is made."""
    crafted = {}
    for skill_line, profession in professions.items():
        for recipe in profession["recipes"]:
            if recipe[5]:
                crafted.setdefault(recipe[5], skill_line)
    linked = 0
    for area_id, zone in zones.items():
        if zone["continent"] != CONTINENT_CATEGORIES:
            continue
        for chain in zone["chains"]:
            for quest_id in chain:
                row = quests[quest_id]
                if row[13]:
                    continue
                items = (questie["quests"].get(str(quest_id)) or {}).get("objectiveItems") or []
                skill = next((crafted[i] for i in items if i in crafted), None)
                if skill:
                    row.extend([None] * (QUEST_CRAFT_INDEX + 1 - len(row)))
                    row[QUEST_CRAFT_INDEX] = skill
                    linked += 1
    log(f"crafting orders linked to a profession: {linked}")


def link_profession_categories(cache: Path, sorts: dict, professions: dict) -> None:
    """Links the quest categories of the professions to their skill line, through the
    English names of the category and the profession."""
    sort_names = {to_int(r["ID"]): r["SortName_lang"] for r in read_table(cache, "QuestSort", "enUS")}
    line_ids = {r["DisplayName_lang"]: to_int(r["ID"]) for r in read_table(cache, "SkillLine", "enUS")
                if to_int(r["ID"]) in professions}
    linked = []
    for sort_id, row in sorts.items():
        skill = line_ids.get(sort_names.get(sort_id))
        if skill:
            row["skill"] = skill
            linked.append(sort_names[sort_id])
    log(f"profession categories: {', '.join(sorted(linked))}")


def fold_crafting_orders(quests: dict, zones: dict, sorts: dict) -> None:
    """Moves the crafting orders linked to a profession into the quest category of that
    profession, where they form one chain of their own, ordered by level; an area that only
    named them is then left out. The addon shows such a chain as a group of orders."""
    by_skill = {row["skill"]: sort_id for sort_id, row in sorts.items() if row.get("skill")}
    moved: dict[int, list[int]] = defaultdict(list)
    for area_id, zone in list(zones.items()):
        if zone["continent"] != CONTINENT_CATEGORIES:
            continue
        kept = []
        for chain in zone["chains"]:
            rest = []
            for quest_id in chain:
                row = quests[quest_id]
                sort_id = by_skill.get(row[QUEST_CRAFT_INDEX]) if len(row) > QUEST_CRAFT_INDEX else None
                if sort_id is None:
                    rest.append(quest_id)
                    continue
                row[0] = -sort_id
                moved[sort_id].append(quest_id)
            if rest:
                kept.append(rest)
        if kept:
            zone["chains"] = kept
        else:
            del zones[area_id]
    for sort_id, quest_ids in moved.items():
        row = sorts[sort_id]
        row["chains"].append(sorted(quest_ids, key=lambda q: (quests[q][2], q)))
        levels = [quests[q][2] for chain in row["chains"] for q in chain if quests[q][2] > 0]
        row["levels"] = [min(levels), max(levels)] if levels else None
    log(f"crafting orders moved to their profession category: {sum(len(q) for q in moved.values())}")


def instance_art(world: World, map_id: int) -> dict:
    """Loading screen of an instance, or the one chosen for it when the client does not ship
    its own."""
    file_id = world.loading_screen(map_id)
    if file_id:
        return world.screen_art(file_id)
    substitute = INSTANCE_SCREENS.get(map_id)
    if isinstance(substitute, int):
        file_id = world.loading_screen(substitute)
        if file_id:
            return world.screen_art(file_id)
    elif substitute:
        file_id = world.shipped.file_id(substitute)
        if file_id and world.shipped(file_id):
            return {"art": file_id, "artFramed": True}
    log(f"WARNING: instance {map_id} has no loading screen")
    return {"art": 0}


def class_backgrounds(world: World) -> dict[int, dict]:
    """Talent background of each class: the top left part of its first talent tree, a
    square of 256 pixels. Keys are class ids."""
    classes = [to_int(r["ID"]) for r in read_table(world.cache, "ChrClasses")]
    tabs = defaultdict(list)
    for row in read_table(world.cache, "TalentTab"):
        for class_id in classes:
            if to_int(row["ClassMask"]) & (1 << (class_id - 1)) and row["BackgroundFile"]:
                tabs[class_id].append((to_int(row["OrderIndex"]), row["BackgroundFile"]))
    result = {}
    for class_id, backgrounds in tabs.items():
        for _, background in sorted(backgrounds):
            file_id = world.shipped.file_id(f"interface/talentframe/{background}-topleft.blp")
            if file_id and world.shipped(file_id):
                result[class_id] = {"art": file_id, "artRatio": 1}
                break
    return result


def build_artwork(world: World, instances: dict) -> dict:
    """Artwork of the groups listed on the left of the other tabs: the talent background of
    each class, a loading screen chosen for each collection kind, and a pool
    of loading screens for the groups the client defines (Legacy challenge categories), so
    that every card of a list shows a different picture."""
    def screen(map_id: int) -> dict:
        file_id = world.loading_screen(map_id)
        if not file_id:
            log(f"WARNING: the loading screen of map {map_id} is not shipped")
        return world.screen_art(file_id) if file_id else {}

    pool, seen = [], set()
    for map_id in [0, 1] + sorted(instances):
        if map_id in (0, 1):
            entry = screen(map_id)
        else:
            instance = instances[map_id]
            entry = {k: instance[k] for k in ("art", "artFramed") if instance.get(k)} if instance["art"] else {}
        if entry and entry["art"] not in seen:
            seen.add(entry["art"])
            pool.append(entry)
    artwork = {
        "classes": class_backgrounds(world),
        "collections": {kind: screen(map_id) for kind, map_id in COLLECTION_SCREENS.items()},
        "pool": pool,
    }
    log(f"artwork: {len(artwork['classes'])} classes, "
        f"{len(artwork['collections'])} collection kinds, {len(pool)} loading screens in the pool")
    return artwork


def build_chains(quest_ids: list[int], quests: dict[int, list]) -> list[list[int]]:
    """Groups the quests of one zone into chains: a chain starts at a quest without an in-zone
    prerequisite and gathers every quest reachable through prerequisites or follow-ups.
    Each chain is ordered by dependency depth, then level, then id."""
    members = set(quest_ids)
    parents: dict[int, set[int]] = defaultdict(set)
    for quest_id in quest_ids:
        row = quests[quest_id]
        for pre in (row[6] or []) + (row[7] or []):
            if pre in members:
                parents[quest_id].add(pre)
        follow = row[9]
        if follow and follow in members and follow != quest_id:
            parents[follow].add(quest_id)
        if row[15] and row[15] in members:
            parents[row[15]].add(quest_id)

    # Connected components of the dependency graph.
    neighbours: dict[int, set[int]] = defaultdict(set)
    for child, ps in parents.items():
        for parent in ps:
            neighbours[child].add(parent)
            neighbours[parent].add(child)

    def depth(quest_id: int, memo: dict[int, int], stack: set[int]) -> int:
        if quest_id in memo:
            return memo[quest_id]
        if quest_id in stack:
            return 0
        stack.add(quest_id)
        value = 1 + max((depth(p, memo, stack) for p in parents.get(quest_id, ())), default=-1)
        stack.discard(quest_id)
        memo[quest_id] = value
        return value

    memo: dict[int, int] = {}
    seen: set[int] = set()
    chains = []
    for quest_id in sorted(quest_ids, key=lambda q: (quests[q][2], q)):
        if quest_id in seen:
            continue
        component, todo = [], [quest_id]
        seen.add(quest_id)
        while todo:
            current = todo.pop()
            component.append(current)
            for other in neighbours.get(current, ()):
                if other not in seen:
                    seen.add(other)
                    todo.append(other)
        component.sort(key=lambda q: (depth(q, memo, set()), quests[q][2], q))
        chains.append(component)
    chains.sort(key=lambda c: (min(quests[q][2] for q in c), c[0]))
    return chains


# ---------------------------------------------------------------------------
# Professions
# ---------------------------------------------------------------------------

def build_professions(cache: Path, questie: dict, referenced: dict, served: "WowheadItems",
                      wowhead_browser: str | None = None) -> dict:
    skill_lines = {to_int(r["ID"]): r for r in read_table(cache, "SkillLine")}
    kept = {}
    for line_id, row in skill_lines.items():
        category = to_int(row["CategoryID"])
        parent = to_int(row["ParentSkillLineID"])
        if is_junk(row["DisplayName_lang"]) or parent:
            continue
        if category == 11:
            kept[line_id] = "gathering" if line_id in GATHERING_PROFESSIONS else "primary"
        elif line_id in SECONDARY_PROFESSIONS:
            kept[line_id] = "secondary"
    # Forever splits every profession into a parent and a child skill line; abilities of both
    # belong to the parent profession.
    owner = {line_id: line_id for line_id in kept}
    for line_id, row in skill_lines.items():
        parent = to_int(row["ParentSkillLineID"])
        if parent in kept and not is_junk(row["DisplayName_lang"]):
            owner[line_id] = parent

    reagents = {}
    for row in read_table(cache, "SpellReagents"):
        pairs = []
        for i in range(8):
            item, count = to_int(row[f"Reagent_{i}"]), to_int(row[f"ReagentCount_{i}"])
            if item > 0 and count > 0:
                pairs.append([item, count])
        if pairs:
            reagents[to_int(row["SpellID"])] = pairs

    creates, learns = {}, {}
    for row in read_table(cache, "SpellEffect"):
        spell = to_int(row["SpellID"])
        if row["Effect"] == EFFECT_CREATE_ITEM and to_int(row["EffectItemType"]):
            creates.setdefault(spell, to_int(row["EffectItemType"]))
        elif row["Effect"] == EFFECT_LEARN_SPELL and to_int(row["EffectTriggerSpell"]):
            learns.setdefault(spell, to_int(row["EffectTriggerSpell"]))

    item_effects = {to_int(r["ID"]): to_int(r["SpellID"]) for r in read_table(cache, "ItemEffect")}
    taught_by: dict[int, list[int]] = defaultdict(list)
    for row in read_table(cache, "ItemXItemEffect"):
        spell = item_effects.get(to_int(row["ItemEffectID"]))
        if not spell:
            continue
        taught = learns.get(spell, spell)
        taught_by[taught].append(to_int(row["ItemID"]))

    # Level an item asks of whoever wears or uses it; level 1 asks nothing.
    item_rows = read_table(cache, "ItemSparse")
    # An item Forever does not serve (content not opened, or not released yet) cannot be made
    # nor used: a recipe making it cannot be learned, and a recipe item teaches nothing.
    recipe_spells = {to_int(r["Spell"]) for r in read_table(cache, "SkillLineAbility") if owner.get(to_int(r["SkillLine"]))}
    served.fetch({creates[s] for s in recipe_spells if s in creates}
                 | {i for s in recipe_spells for i in taught_by.get(s, [])}
                 | {pair[0] for s in recipe_spells for pair in reagents.get(s, [])})
    unserved = defaultdict(int)
    required_levels = {to_int(r["ID"]): to_int(r["RequiredLevel"]) for r in item_rows if to_int(r["RequiredLevel"]) > 1}
    # Rank a recipe item asks for to learn its recipe.
    required_ranks = {to_int(r["ID"]): to_int(r["RequiredSkillRank"]) for r in item_rows
                      if to_int(r["RequiredSkillRank"]) > 0}

    ranks = WowheadRanks(cache, wowhead_browser)
    ranks.fetch(kept)

    items, npcs = questie["items"], questie["npcs"]
    professions = {}
    for row in read_table(cache, "SkillLineAbility"):
        line = owner.get(to_int(row["SkillLine"]))
        spell = to_int(row["Spell"])
        if not line or not (spell in reagents or spell in creates):
            continue
        if spell in creates and not served.served(creates[spell]):
            unserved["recipes making an item Forever does not serve"] += 1
            continue
        sources = []
        for recipe_item in sorted(set(taught_by.get(spell, []))):
            if not served.served(recipe_item):
                unserved["recipe items Forever does not serve"] += 1
                continue
            entry = items.get(str(recipe_item)) or {}
            source = {"item": recipe_item}
            for key in ("vendors", "npcDrops", "objectDrops", "questRewards"):
                ids = [to_int(x) for x in entry.get(key) or []]
                if key in ("vendors", "npcDrops"):
                    # Prefer the most relevant sources: named, placed NPCs, lowest level first.
                    ids = [x for x in ids if str(x) in npcs and npcs[str(x)].get("spawn")]
                    ids.sort(key=lambda x: (to_int(npcs[str(x)].get("minLevel")), x))
                if ids:
                    source[key] = ids[:MAX_SOURCES_PER_KIND]
                    if key in ("vendors", "npcDrops"):
                        referenced["npcs"].update(source[key])
                    elif key == "objectDrops":
                        referenced["objects"].update(source[key])
            sources.append(source)
            referenced["items"].add(recipe_item)
        acquire = to_int(row["AcquireMethod"])
        # Rank the recipe is learned at: 1 when it comes with the profession itself (acquire
        # method 2); the rank the profession reaches when it comes on its own (other methods),
        # which Wowhead lists and the ability's yellow threshold gives otherwise; the lowest
        # rank its recipe items ask for, which the game enforces on the item; the rank Wowhead
        # lists for trainers, whose requirements are the server's and absent from the client
        # tables; or the ability's own minimum when it sets one.
        item_ranks = [required_ranks[s["item"]] for s in sources if s["item"] in required_ranks]
        own_minimum = to_int(row["MinSkillLineRank"])
        if acquire == 2:
            learn_rank = 1
        elif acquire != 0:
            learn_rank = ranks.get(line, spell) or to_int(row["TrivialSkillLineRankLow"]) or 1
        elif item_ranks:
            learn_rank = min(item_ranks)
        else:
            learn_rank = ranks.get(line, spell) or (own_minimum if own_minimum > 1 else None)
        recipe = [
            spell,
            learn_rank,
            to_int(row["TrivialSkillLineRankLow"]),
            to_int(row["TrivialSkillLineRankHigh"]),
            # 0 = trainer or recipe item, anything else = learned automatically with the skill.
            0 if acquire == 0 else 1,
            creates.get(spell),
            reagents.get(spell),
            sources or None,
            required_levels.get(creates.get(spell)),
        ]
        professions.setdefault(line, {"kind": kept[line], "icon": to_int(skill_lines[line]["SpellIconFileID"]), "recipes": {}})
        professions[line]["recipes"].setdefault(spell, recipe)

    for reason, count in sorted(unserved.items()):
        log(f"left out: {count} {reason}")
    result = {}
    for line, entry in professions.items():
        recipes = sorted(entry["recipes"].values(), key=lambda r: (r[1] if r[1] is not None else 10 ** 6, r[0]))
        result[line] = {"kind": entry["kind"], "icon": entry["icon"], "recipes": recipes}
        log(f"profession {line} ({skill_lines[line]['DisplayName_lang']}): {len(recipes)} recipes")
    for line, kind in kept.items():
        result.setdefault(line, {"kind": kind, "icon": to_int(skill_lines[line]["SpellIconFileID"]), "recipes": []})
    return result


# ---------------------------------------------------------------------------
# Instances
# ---------------------------------------------------------------------------

def build_instances(cache: Path, world: World, instance_quests: dict[int, list[int]], quests: dict) -> tuple[dict, dict]:
    encounters: dict[int, dict[str, dict]] = defaultdict(dict)
    for row in read_table(cache, "DungeonEncounter"):
        name = row["Name_lang"]
        if is_junk(name):
            continue
        map_id = to_int(row["MapID"])
        current = encounters[map_id].get(name)
        # The same boss appears once per difficulty; keep the lowest difficulty row.
        if current is None or to_int(row["DifficultyID"]) < current["difficulty"]:
            encounters[map_id][name] = {"id": to_int(row["ID"]), "order": to_int(row["OrderIndex"]),
                                        "difficulty": to_int(row["DifficultyID"])}

    instances = {}
    for map_id, row in world.maps.items():
        kind = to_int(row["InstanceType"])
        if kind not in (INSTANCE_DUNGEON, INSTANCE_RAID) or is_junk(row["MapName_lang"]):
            continue
        bosses = sorted(encounters.get(map_id, {}).values(), key=lambda e: (e["order"], e["id"]))
        quest_ids = instance_quests.get(map_id, [])
        if not bosses and not quest_ids:
            continue
        levels = [quests[q][2] for q in quest_ids if q in quests and quests[q][2] > 0]
        instances[map_id] = {
            "kind": kind,
            "area": world.instance_area.get(map_id, 0),
            "players": to_int(row.get("MaxPlayers")),
            **instance_art(world, map_id),
            "bosses": [e["id"] for e in bosses],
            "chains": build_chains(quest_ids, quests) if quest_ids else [],
            "levels": [min(levels), max(levels)] if levels else None,
        }
    log(f"instances: {sum(1 for i in instances.values() if i['kind'] == INSTANCE_DUNGEON)} dungeons, "
        f"{sum(1 for i in instances.values() if i['kind'] == INSTANCE_RAID)} raids")
    return instances, encounters


# ---------------------------------------------------------------------------
# Collections
# ---------------------------------------------------------------------------

def build_collections(cache: Path, served: WowheadItems) -> dict:
    mounts = sorted(to_int(r["ID"]) for r in read_table(cache, "Mount") if not is_junk(r["Name_lang"]))
    pets = sorted(to_int(r["ID"]) for r in read_table(cache, "BattlePetSpecies"))
    # A toy whose item Forever does not serve cannot be collected.
    all_toys = {to_int(r["ItemID"]) for r in read_table(cache, "Toy") if to_int(r["ItemID"])}
    served.fetch(all_toys)
    toys = sorted(t for t in all_toys if served.served(t))
    if len(toys) < len(all_toys):
        log(f"left out: {len(all_toys) - len(toys)} toys Forever does not serve")
    sets = sorted(to_int(r["ID"]) for r in read_table(cache, "TransmogSet") if not is_junk(r["Name_lang"]))
    titles = sorted({to_int(r["Mask_ID"]) for r in read_table(cache, "CharTitles") if not is_junk(r["Name_lang"])})
    log(f"collections: {len(mounts)} mounts, {len(pets)} pets, {len(toys)} toys, {len(sets)} sets, {len(titles)} titles")
    return {"mounts": mounts, "pets": pets, "toys": toys, "sets": sets, "titles": titles}


# ---------------------------------------------------------------------------
# Constants and localized client strings
# ---------------------------------------------------------------------------

def build_races(cache: Path) -> dict:
    races, alliance, horde = {}, 0, 0
    for row in read_table(cache, "ChrRaces"):
        bit = to_int(row["PlayableRaceBit"], -1)
        if bit < 0:
            continue
        races[to_int(row["ID"])] = bit
        side = to_int(row["Alliance"], -1)
        if side == 0:
            alliance |= 1 << bit
        elif side == 1:
            horde |= 1 << bit
    return {"raceBits": races, "allianceRaces": alliance, "hordeRaces": horde}


def french_spacing(text: str) -> str:
    """French typography as the client writes it: a no-break space before : ; ! ? and the
    closing guillemet, and after the opening one, so that no line starts with a lone sign."""
    text = re.sub(r"[ \u00a0](?=[:;!?\u00bb])", "\u00a0", text)
    return re.sub(r"\u00ab[ \u00a0]", "\u00ab\u00a0", text)


TYPOGRAPHY = {"frFR": french_spacing}


def quest_titles(cache: Path, locale: str, questie: dict, quests: dict, wowhead_limit: int | None = None) -> dict:
    """Quest titles of a locale, used when the server does not answer the client: the
    QuestieDB translation, otherwise the title read on Wowhead. English has the QuestieDB
    names of the quest rows."""
    if locale == "enUS":
        return {}
    translated = questie.get("questTitles", {}).get(locale, {})
    titles = {q: translated[str(q)] for q in quests if translated.get(str(q))}
    wowhead = WowheadTitles(cache, locale, wowhead_limit)
    wowhead.fetch(q for q in quests if q not in titles)
    for quest_id in quests:
        if quest_id not in titles and wowhead.get(quest_id):
            titles[quest_id] = wowhead.get(quest_id)
    typography = TYPOGRAPHY.get(locale)
    if typography:
        titles = {quest_id: typography(title) for quest_id, title in titles.items()}
    log(f"{locale} quest titles: {len(titles)} of {len(quests)} "
        f"({sum(1 for q in quests if translated.get(str(q)))} from QuestieDB)")
    return dict(sorted(titles.items()))


def shown_items(professions: dict, toys: list[int], entities: dict) -> set[int]:
    """Items the addon names: the recipes' created items, reagents and recipe items, the toys
    and the items that start quests. The client asks the server for an item's name, and the
    server may leave the request unanswered for an item it does not serve."""
    items = set(toys) | set(entities["items"])
    for profession in professions.values():
        for recipe in profession["recipes"]:
            if recipe[5]:
                items.add(recipe[5])
            items.update(reagent[0] for reagent in recipe[6] or [])
            items.update(source["item"] for source in recipe[7] or [])
    return items


def build_strings(cache: Path, locale: str, zones: dict, sorts: dict, professions: dict,
                  instances: dict, encounter_ids: set[int], toys: list[int], titles: dict,
                  item_ids: set[int], served: WowheadItems) -> dict:
    """Client strings the game API does not expose, used when the client cannot provide them."""
    areas = {to_int(r["ID"]): r["AreaName_lang"] for r in read_table(cache, "AreaTable", locale)}
    map_names = {to_int(r["ID"]): r["Name_lang"] for r in read_table(cache, "UiMap", locale)}
    sort_names = {to_int(r["ID"]): r["SortName_lang"] for r in read_table(cache, "QuestSort", locale)}
    lines = {to_int(r["ID"]): r["DisplayName_lang"] for r in read_table(cache, "SkillLine", locale)}
    bosses = {to_int(r["ID"]): r["Name_lang"] for r in read_table(cache, "DungeonEncounter", locale)}
    toy_sources = {to_int(r["ItemID"]): r["SourceText_lang"] for r in read_table(cache, "Toy", locale)}
    item_names = {to_int(r["ID"]): r["Display_lang"] for r in read_table(cache, "ItemSparse", locale)
                  if to_int(r["ID"]) in item_ids and r["Display_lang"] and not is_junk(r["Display_lang"])}
    # Items the server sends the client itself: their names as Wowhead publishes them for Forever.
    for item in item_ids - set(item_names):
        name = served.name(item, locale)
        if name:
            item_names[item] = name
    wanted_areas = set(zones) | {i["area"] for i in instances.values()}
    return {
        "areas": {a: areas[a] for a in sorted(wanted_areas) if areas.get(a)},
        # Zones are named after their map, as on the world map: some area names of the
        # localized clients add the English name in parentheses.
        "maps": {m: map_names[m] for m in sorted({z["uiMap"] for z in zones.values() if z.get("uiMap")})
                 if map_names.get(m)},
        "questSorts": {s: sort_names[s] for s in sorted(sorts) if sort_names.get(s)},
        "skillLines": {s: lines[s] for s in sorted(professions) if lines.get(s)},
        "encounters": {e: bosses[e] for e in sorted(encounter_ids) if bosses.get(e)},
        "toySources": {t: toy_sources[t] for t in toys if toy_sources.get(t)},
        "quests": titles,
        "items": dict(sorted(item_names.items())),
    }


def build_entities(world: World, questie: dict, referenced: dict, quests: dict, cache: Path,
                   wowhead_browser: str | None) -> dict:
    """Quest givers and recipe sources: English fallback name and one map position
    {areaId, x, y, uiMapId} (coordinates in percent of the map). An item that starts a quest
    also tells where it comes from, as the recipe items do: from QuestieDB, or else from
    Wowhead. The craftsman's writs are left without: no source documents where they come from."""
    def place(entity: dict) -> list | None:
        spawn = entity.get("spawn")
        if not spawn:
            return None
        area = to_int(spawn["zone"])
        ui_map = world.area_to_ui_map.get(area) or world.area_to_ui_map.get(world.top_area(area))
        return [area, round(float(spawn["x"]), 1), round(float(spawn["y"]), 1), ui_map]

    starting = {row[11][1] for row in quests.values()
                if row[11] and row[11][0] == 3 and not (len(row) > QUEST_CRAFT_INDEX and row[QUEST_CRAFT_INDEX])}
    unknown = [i for i in sorted(starting) if not item_sources(questie, i, {})]
    wowhead = WowheadItemSources(cache, wowhead_browser)
    wowhead.fetch(unknown)
    sources = {}
    for item_id in sorted(starting):
        source = item_sources(questie, item_id, wowhead.get(item_id))
        if source:
            sources[item_id] = source
            referenced["npcs"].update(source.get("npcDrops", []) + source.get("vendors", []))
            referenced["objects"].update(source.get("objectDrops", []))
            referenced["items"].update(source.get("itemDrops", []))
    log(f"items starting a quest: {len(sources)} of {len(starting)} with a source "
        f"({sum(1 for i in unknown if wowhead.get(i))} from Wowhead)")

    npcs = {}
    for npc_id in sorted(referenced["npcs"]):
        entity = questie["npcs"].get(str(npc_id))
        if entity:
            npcs[npc_id] = [entity.get("name"), place(entity)]
    objects = {}
    for object_id in sorted(referenced["objects"]):
        entity = questie["objects"].get(str(object_id))
        if entity:
            objects[object_id] = [entity.get("name"), place(entity)]
    items = {}
    for item_id in sorted(referenced["items"]):
        entity = questie["items"].get(str(item_id))
        if entity:
            items[item_id] = [entity.get("name"), sources.get(item_id)]
    return {"npcs": npcs, "objects": objects, "items": items}


def item_sources(questie: dict, item_id: int, wowhead: dict) -> dict:
    """Where an item comes from, as the recipe items' sources: {vendors, npcDrops, objectDrops,
    itemDrops, questRewards}, each a few ids. NPCs are kept when QuestieDB places them, lowest
    level first; QuestieDB's sources come first, Wowhead's fill in when it has none."""
    npcs, objects, items = questie["npcs"], questie["objects"], questie["items"]
    entry = items.get(str(item_id)) or {}
    source = {}
    for key in ("vendors", "npcDrops", "objectDrops", "itemDrops", "questRewards"):
        ids = [to_int(x) for x in entry.get(key) or wowhead.get(key) or []]
        if key in ("vendors", "npcDrops"):
            ids = [x for x in ids if str(x) in npcs and npcs[str(x)].get("spawn")]
            ids.sort(key=lambda x: (to_int(npcs[str(x)].get("minLevel")), x))
        elif key == "objectDrops":
            ids = [x for x in ids if str(x) in objects]
        elif key == "itemDrops":
            ids = [x for x in ids if str(x) in items]
        elif key == "questRewards":
            ids = [x for x in ids if str(x) in questie["quests"]]
        if ids:
            source[key] = ids[:MAX_SOURCES_PER_KIND]
    return source


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--build", default=DEFAULT_BUILD, help="WoW Forever client build to read the tables of")
    parser.add_argument("--cache", type=Path, default=ROOT / ".cache", help="download cache directory")
    parser.add_argument("--questiedb", type=Path, default=None, help="existing QuestieDB checkout (cloned into the cache otherwise)")
    parser.add_argument("--questie", type=Path, default=None,
                        help="existing Questie checkout, for its corrections (cloned into the cache otherwise)")
    parser.add_argument("--wowhead-limit", type=int, default=None, help="read at most this many Wowhead quest titles in this run")
    parser.add_argument("--wowhead-browser", default=None,
                        help="read Wowhead's profession and item pages through a running browser, at its remote debugging address")
    parser.add_argument("--offline", action="store_true", help="build from the cache alone, without any download")
    args = parser.parse_args()
    global OFFLINE
    OFFLINE = args.offline

    cache = args.cache / args.build
    fetch_tables(cache, args.build)
    questiedb = args.questiedb or args.cache / "QuestieDB"
    questie = load_questie(questiedb, cache)
    hidden = QuestieHidden(args.questie or args.cache / "Questie", cache, questie_lua(questiedb))
    shipped = ShippedFiles(cache, args.build)
    world = World(cache, questie, shipped)
    valid_ids = {to_int(r["ID"]) for r in read_table(cache, "QuestV2")}

    quests, zones, sorts, extra = build_quests(world, questie, valid_ids, hidden.left_out())
    referenced = extra["referenced"]
    served = WowheadItems(cache)
    professions = build_professions(cache, questie, referenced, served, args.wowhead_browser)
    link_crafting_orders(quests, zones, questie, professions)
    link_profession_categories(cache, sorts, professions)
    fold_crafting_orders(quests, zones, sorts)
    instances, encounters = build_instances(cache, world, extra["instances"], quests)
    collections = build_collections(cache, served)
    entities = build_entities(world, questie, referenced, quests, cache, args.wowhead_browser)
    encounter_ids = {boss for instance in instances.values() for boss in instance["bosses"]}

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    attribution = "Quest structure from QuestieDB (GPL-3.0); identifiers from the WoW Forever client tables."
    write_lua("Quests.lua", attribution, [("Quests", quests)], args.build)
    write_lua("Events.lua", "World events and their quests from Questie (GPL-3.0).",
              [("Events", build_events(hidden, quests))], args.build)
    write_lua("Zones.lua", attribution, [("Zones", zones), ("QuestSorts", sorts)],
              args.build)
    write_lua("Entities.lua", "Quest givers and recipe sources from QuestieDB (GPL-3.0).",
              [("Npcs", entities["npcs"]), ("Objects", entities["objects"]), ("Items", entities["items"])], args.build)
    write_lua("Professions.lua", "Recipes from the client tables; recipe sources from QuestieDB (GPL-3.0).",
              [("Professions", professions)], args.build)
    write_lua("Instances.lua", attribution, [("Instances", instances)], args.build)
    write_lua("Collections.lua", "Collectible identifiers from the client tables.",
              [("Collections", collections)], args.build)
    write_lua("Artwork.lua", "Artwork identifiers from the client tables.",
              [("Artwork", build_artwork(world, instances))], args.build)
    write_lua("Constants.lua", "Race bits from the client tables.", [("Races", build_races(cache)),
              ("Build", args.build)], args.build)
    item_ids = shown_items(professions, collections["toys"], entities)
    served.fetch(item_ids)
    for locale in LOCALES:
        strings = build_strings(cache, locale, zones, sorts, professions, instances, encounter_ids, collections["toys"],
                                quest_titles(cache, locale, questie, quests, args.wowhead_limit), item_ids, served)
        name = f"Strings.{locale}.lua"
        lines = [
            "-- Generated by tools/build_data.py. Do not edit by hand.",
            f"-- Localized client strings ({locale}) for texts the game API does not expose.",
            "local _, ns = ...",
            f'if GetLocale() ~= "{locale}" and "{locale}" ~= "enUS" then return end',
            "ns.Data = ns.Data or {}",
            "ns.Data.Strings = ns.Data.Strings or {}",
            f'ns.Data.Strings["{locale}"] = {lua_value(strings)}',
        ]
        (DATA_DIR / name).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        log(f"wrote Data/{name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
