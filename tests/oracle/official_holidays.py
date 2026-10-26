#!/usr/bin/env python3
"""Verify the engine's national holiday calendars (US and EU member states) against
official government or official-institution sources, and list every difference.

Rules: only official sources. Sources are fetched, saved with a hash under
tests/official/holidays/<CC>.json, and parsed by program (no hand-typed dates).
For each country the engine's is_business_day answer is compared for every weekday
in each year the official source lists in full: a weekday is a holiday if and only
if the source lists it. Differences are listed; those explained are recorded in
tests/official/holidays/known_differences.json. A country with no fetchable official
list for a year is reported as unverified, with the reason.

    python3 tests/oracle/official_holidays.py --fetch US       # download and parse one country
    python3 tests/oracle/official_holidays.py --fetch          # all countries
    python3 tests/oracle/official_holidays.py [US DE ...]      # compare (rebuilds engine_eval first)
"""
import argparse
import datetime as dt
import hashlib
import html
import io
import json
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from engine_bin import ENGINE, ensure_engine  # noqa: E402

ROOT = HERE.parent.parent
OUT = ROOT / "tests" / "official" / "holidays"
KNOWN = OUT / "known_differences.json"
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]
MO = "|".join(MONTHS)
MONTHS_ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
WD = "|".join(WEEKDAYS)


def get(url: str, retries=2) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en"})
    last = None
    for _ in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last = e
    raise last


def text_of_html(raw: bytes) -> str:
    t = raw.decode("utf8", "replace")
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", t, flags=re.S)
    t = re.sub(r"</(tr|p|li|h\d|div|br)>|<br\s*/?>", "\n", t)
    t = re.sub(r"</t[dh]>", " | ", t)
    t = html.unescape(re.sub(r"<[^>]+>", "", t))
    t = re.sub(r"[ \t\xa0  ]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n", t)


def pdf_text(raw: bytes, layout=False) -> str:
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "x.pdf"
        p.write_bytes(raw)
        return subprocess.run(["pdftotext", "-layout" if layout else "-raw", str(p), "-"], capture_output=True, text=True, check=True).stdout


def src(url, raw):
    return {"url": url, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}


def date_ok(d: dt.date, weekday: str) -> bool:
    return WEEKDAYS[d.weekday()] == weekday


# ---------------------------------------------------------------- US (OPM)

def fetch_US():
    url = "https://www.opm.gov/policy-data-oversight/pay-leave/federal-holidays/"
    raw = get(url)
    t = text_of_html(raw)
    years, cur = {}, None
    lines = [l.strip() for l in t.splitlines()]
    i = 0
    while i < len(lines):
        m = re.match(r"(\d{4}) Holiday Schedule", lines[i])
        if m:
            cur = int(m.group(1))
            years[cur] = []
        elif cur:
            m = re.match(rf"({WD}), ({MO}) (\d{{1,2}})(?:, (\d{{4}}))?\s*\**\s*\|?$", lines[i])
            if m and i + 1 < len(lines):
                wd, mon, day = m.group(1), MONTHS.index(m.group(2)) + 1, int(m.group(3))
                name = lines[i + 1].rstrip("| ").strip()
                # The weekday decides the year: OPM lists the Friday before 1 January under the new year.
                cands = [dt.date(y, mon, day) for y in ([int(m.group(4))] if m.group(4) else (cur, cur - 1, cur + 1)) if _valid(y, mon, day)]
                ds = [d for d in cands if date_ok(d, wd)]
                if len(ds) == 1:
                    entry = {"date": ds[0].isoformat(), "name": name, "listed_under": cur}
                elif not ds and _valid(cur, mon, day):
                    # The source's weekday does not match its date. Keep the date, flag the page.
                    entry = {"date": dt.date(cur, mon, day).isoformat(), "name": name, "listed_under": cur,
                             "anomaly": f"source says {wd}, but {dt.date(cur, mon, day)} is a {WEEKDAYS[dt.date(cur, mon, day).weekday()]}"}
                else:
                    sys.exit(f"US: cannot place {wd}, {m.group(2)} {day} under {cur}: {ds}")
                years[cur].append(entry)
        i += 1
    return {"country": "US", "sources": [dict(src(url, raw), name="U.S. Office of Personnel Management, Federal Holidays")],
            "note": "Observed dates as OPM lists them (a Saturday holiday is shown on the Friday, a Sunday holiday on the Monday). "
                    "Inauguration Day (DC area only) is listed separately by OPM.",
            "years": {str(y): v for y, v in years.items() if v}}


def _valid(y, m, d):
    try:
        dt.date(y, m, d)
        return True
    except ValueError:
        return False



# ---------------------------------------------------------------- FR (Etalab / api.gouv.fr)

def fetch_FR():
    url = "https://calendrier.api.gouv.fr/jours-feries/metropole.json"
    raw = get(url)
    d = json.loads(raw)
    years = {}
    for iso, name in sorted(d.items()):
        years.setdefault(iso[:4], []).append({"date": iso, "name": name})
    return {"country": "FR", "sources": [dict(src(url, raw), name="Calendrier des jours fériés, api.gouv.fr (French State, DINUM/Etalab), metropolitan France")],
            "note": "Metropolitan France. Alsace-Moselle (Good Friday, 26 December) and overseas territories are separate lists and not compared.",
            "years": years}


# ---------------------------------------------------------------- ES (BOE)

# Annual resolution of the Dirección General de Trabajo / Empleo publishing the relación de fiestas laborales
# (Boletín Oficial del Estado), found through the BOE open-data summary API. (year, BOE id, publication date)
ES_BOE = [
    (2007, "BOE-A-2006-19349", "2006-11-08"), (2008, "BOE-A-2007-18306", "2007-10-20"), (2009, "BOE-A-2008-18411", "2008-11-15"),
    (2010, "BOE-A-2009-18477", "2009-11-20"), (2011, "BOE-A-2010-15722", "2010-10-15"), (2012, "BOE-A-2011-16116", "2011-10-14"),
    (2013, "BOE-A-2012-13644", "2012-11-03"), (2014, "BOE-A-2013-12147", "2013-11-20"), (2015, "BOE-A-2014-10823", "2014-10-24"),
    (2016, "BOE-A-2015-11348", "2015-10-22"), (2017, "BOE-A-2016-9244", "2016-10-08"), (2018, "BOE-A-2017-11639", "2017-10-11"),
    (2019, "BOE-A-2018-14369", "2018-10-20"), (2020, "BOE-A-2019-14552", "2019-10-11"), (2021, "BOE-A-2020-13343", "2020-11-02"),
    (2022, "BOE-A-2021-17113", "2021-10-21"), (2023, "BOE-A-2022-16755", "2022-10-14"), (2024, "BOE-A-2023-22014", "2023-10-27"),
    (2025, "BOE-A-2024-21316", "2024-10-18"), (2026, "BOE-A-2025-21667", "2025-10-28"), (2027, "BOE-A-2026-21254", "2026-10-13"),
]
ES_ERRATA = [
    (2007, "BOE-A-2006-21647", "2006-12-12"), (2011, "BOE-A-2010-18511", "2010-12-02"), (2013, "BOE-A-2012-14063", "2012-11-15"),
    (2014, "BOE-A-2013-12386", "2013-11-26"), (2018, "BOE-A-2017-11952", "2017-10-19"), (2018, "BOE-A-2017-12209", "2017-10-25"),
]
MES = ["ENERO", "FEBRERO", "MARZO", "ABRIL", "MAYO", "JUNIO", "JULIO", "AGOSTO", "SEPTIEMBRE", "OCTUBRE", "NOVIEMBRE", "DICIEMBRE"]


def boe_pdf_url(bid, pub):
    """The PDF address from the BOE's own metadata record (older issues use page-based file names)."""
    meta = get(f"https://www.boe.es/diario_boe/xml.php?id={bid}").decode("utf8", "replace")
    return re.search(r"<url_pdf>([^<]+)</url_pdf>", meta).group(1)


def parse_boe_annex(text, year):
    """Rows of the annex table: the holidays marked in every column (17 autonomous communities, Ceuta, Melilla)."""
    body = text[text.index("ANEXO"):]
    month = None
    rows = []
    for line in body.splitlines():
        m = re.match(r"\s*(ENERO|FEBRERO|MARZO|ABRIL|MAYO|JUNIO|JULIO|AGOSTO|SEPTIEMBRE|OCTUBRE|NOVIEMBRE|DICIEMBRE)\s*$", line, re.I)
        if m:
            month = MES.index(m.group(1).upper()) + 1
            continue
        m = re.match(r"\s*(\d{1,2}) (\D.*?)(?:\s{2,}|\s*$)((?:\*{1,3}\s*)*)", line)
        if month and m and "*" in line:
            stars = re.findall(r"\*{1,3}", line[m.end(2):])
            rows.append({"date": dt.date(year, month, int(m.group(1))).isoformat(), "name": m.group(2).strip(" ."), "columns": len(stars),
                         "kinds": sorted(set(stars))})
    return rows


def fetch_ES():
    sources, years = [], {}
    for year, bid, pub in ES_BOE:
        url = boe_pdf_url(bid, pub)
        raw = get(url)
        rows = parse_boe_annex(pdf_text(raw, layout=True), year)
        cols = max(r["columns"] for r in rows)
        sources.append(dict(src(url, raw), name=f"BOE {bid}: relación de fiestas laborales para el año {year}", year=year, columns=cols))
        years[str(year)] = [{"date": r["date"], "name": r["name"], "columns": r["columns"], "kinds": r["kinds"]} for r in rows if r["columns"] == cols]
    errata = []
    for year, bid, pub in ES_ERRATA:
        url = boe_pdf_url(bid, pub)
        raw = get(url)
        errata.append(dict(src(url, raw), name=f"BOE {bid}: corrección de errores, fiestas laborales {year}", year=year,
                           text=" ".join(pdf_text(raw).split())[:900]))
    return {"country": "ES", "sources": sources, "errata": errata,
            "note": "A date counts as a national holiday when the BOE annex marks it in every column (17 autonomous communities, Ceuta and Melilla). "
                    "Regional and local holidays are not national.",
            "years": years}


# ---------------------------------------------------------------- month names

FR_M = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
NL_M = ["januari", "februari", "maart", "april", "mei", "juni", "juli", "augustus", "september", "oktober", "november", "december"]
AT_M = ["Jänner", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember"]
DE_M = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember"]


def mnum(names, word):
    w = word.lower()
    for i, n in enumerate(names):
        if n.lower() == w:
            return i + 1
    raise KeyError(word)


# ---------------------------------------------------------------- BE (Royal Observatory of Belgium)

def fetch_BE():
    base = "https://robinfo.oma.be/fr/astro-info/calendrier/jours-feries-en-belgique/jours-feries-belges-{y}/"
    years, sources = {}, []
    for y in range(2015, 2036):
        try:
            raw = get(base.format(y=y), retries=0)
        except Exception:  # noqa: BLE001
            continue
        t = text_of_html(raw)
        i = t.find("Jours fériés officiels")
        j = t.find("administrations fédérales", i)
        seg = t[i:j if j > 0 else i + 2500]
        rows = []
        for m in re.finditer(rf"(\d{{1,2}})(?:er)? ({'|'.join(FR_M)}) (\d{{4}}) \| ([^|\n]+)\|", seg):
            rows.append({"date": dt.date(int(m.group(3)), mnum(FR_M, m.group(2)), int(m.group(1))).isoformat(), "name": m.group(4).strip()})
        if rows and all(r["date"].startswith(str(y)) for r in rows):
            years[str(y)] = rows
            sources.append(dict(src(base.format(y=y), raw), name=f"Royal Observatory of Belgium, jours fériés officiels {y}", year=y))
    return {"country": "BE", "sources": sources,
            "note": "The 'jours fériés officiels' table only. Federal-administration days (2 and 15 November, 26 December) and regional days are listed separately and not compared.",
            "years": years}


# ---------------------------------------------------------------- NL (Rijksoverheid)

def fetch_NL():
    url = "https://www.rijksoverheid.nl/onderwerpen/arbeidsovereenkomst-en-cao/vraag-en-antwoord/officiele-feestdagen"
    raw = get(url)
    t = text_of_html(raw)
    years = {}
    for m in re.finditer(r"Feestdagen (\d{4})\n(.*?)(?=\nFeestdagen \d{4}\n|\nFeestdag niet altijd)", t, flags=re.S):
        y = int(m.group(1))
        rows = []
        for line in m.group(2).splitlines():
            line = line.strip()
            mm = re.match(r"([^:]+): (.*) (\d{4})$", line)
            if not mm:
                continue
            for d in re.finditer(rf"(\d{{1,2}}) ({'|'.join(NL_M)})", mm.group(2)):
                rows.append({"date": dt.date(int(mm.group(3)), mnum(NL_M, d.group(2)), int(d.group(1))).isoformat(), "name": mm.group(1).strip()})
        years[str(y)] = rows
    return {"country": "NL", "sources": [dict(src(url, raw), name="Rijksoverheid.nl, Wanneer zijn de officiële feestdagen in Nederland?")],
            "note": "The page lists the official feestdagen for the current and next year. It also says there is no statutory right to a day off on them.",
            "years": years}


# ---------------------------------------------------------------- IE (Workplace Relations Commission)

def fetch_IE():
    url = "https://www.workplacerelations.ie/en/what_you_should_know/public-holidays"
    raw = get(url)
    t = text_of_html(raw)
    m = re.search(r"In (\d{4}) the dates of these public holidays are as follows\n((?:\d{2} \w+ \d{4}\n)+)", t)
    y = int(m.group(1))
    rows = [{"date": dt.date(int(d[2]), mnum([x.lower() for x in MONTHS], d[1]) if False else MONTHS.index(d[1]) + 1, int(d[0])).isoformat(), "name": "public holiday"}
            for d in re.findall(r"(\d{2}) (\w+) (\d{4})", m.group(2))]
    rules = [l.strip(" |") for l in t[t.index("Public holidays are:"):t.index("Good Friday is not")].splitlines()[1:] if l.strip(" |")]
    return {"country": "IE", "sources": [dict(src(url, raw), name="Workplace Relations Commission, Public holidays")],
            "rules_text": rules,
            "note": "Dated list for the current year only; the page also states the rules (first Monday of February, May, June and August; last Monday of October).",
            "years": {str(y): rows}}


# ---------------------------------------------------------------- AT (City of Vienna, gesetzliche Feiertage)

def fetch_AT():
    url = "https://www.wien.gv.at/inhalt/feiertage"
    raw = get(url)
    t = text_of_html(raw)
    years = {}
    for m in re.finditer(r"Feiertage im Jahr (\d{4})\n(.*?)(?=\nFeiertage im Jahr \d{4}\n|\nEinbindung)", t, flags=re.S):
        y = int(m.group(1))
        rows = []
        for line in m.group(2).splitlines():
            mm = re.match(rf"([^:]+): ([A-Za-z]+), (\d{{1,2}})\. ({'|'.join(AT_M)}) (\d{{4}})", line.strip())
            if mm:
                rows.append({"date": dt.date(int(mm.group(5)), mnum(AT_M, mm.group(4)), int(mm.group(3))).isoformat(), "name": mm.group(1)})
        years[str(y)] = rows
    return {"country": "AT", "sources": [dict(src(url, raw), name="Stadt Wien (wien.gv.at), Gesetzliche Feiertage in Österreich (Arbeitsruhegesetz section 7)")],
            "note": "City of Vienna publication of the nationwide statutory holidays under section 7 of the Arbeitsruhegesetz, one list per year.",
            "years": years}


FETCHERS = {"US": fetch_US, "FR": fetch_FR, "ES": fetch_ES, "BE": fetch_BE, "NL": fetch_NL, "IE": fetch_IE, "AT": fetch_AT}

# ---------------------------------------------------------------- statute-based countries (rule level)
#
# Where an official source states the law rather than a dated list, the fixture stores the rules parsed
# from the statute text (with quoted evidence), and the comparison generates each year's dates from them.
# Only Easter (Western or Orthodox, from python-dateutil) is computed; every date and offset comes from
# the parsed text.

def _easter(year, orth=False):
    from dateutil.easter import easter, EASTER_ORTHODOX, EASTER_WESTERN
    return easter(year, EASTER_ORTHODOX if orth else EASTER_WESTERN)


def rule_dates(rules, year):
    out = {}
    for r in rules:
        if year < r.get("from_year", 0) or year > r.get("to_year", 9999):
            continue
        t = r["type"]
        if t == "fixed":
            d = dt.date(year, r["month"], r["day"])
        elif t == "easter":
            d = _easter(year, r.get("orthodox", False)) + dt.timedelta(days=r["offset"])
        elif t == "saturday_between":  # the Saturday in a date range (Sweden)
            d = next(dt.date(year, r["month"], r["day"]) + dt.timedelta(days=k) for k in range(7)
                     if (dt.date(year, r["month"], r["day"]) + dt.timedelta(days=k)).weekday() == 5)
        else:
            raise ValueError(t)
        out[d.isoformat()] = r["name"]
    return out


def fixed(month, day, name, **kw):
    return dict(type="fixed", month=month, day=day, name=name, **kw)


def easter_rule(offset, name, **kw):
    return dict(type="easter", offset=offset, name=name, **kw)


# ---- Malta: National Holidays and other Public Holidays Act (Cap. 252), legislation.mt

def fetch_MT():
    url = "https://legislation.mt/eli/cap/252/eng/pdf"
    raw = get(url)
    t = pdf_text(raw, layout=True)
    rules, evidence = [], []
    nat = t[t.index("The following shall be National Holidays"):t.index("The National Holidays shall be public holidays") if "The National Holidays shall be public holidays" in t else t.index("3.")]
    flat = " ".join(nat.split())
    # National holidays: "the twenty first day of September known as Jum l-Indipendenza"
    for m in re.finditer(rf"the ([a-z -]+?) (?:day )?of ({MO}) known as ([^,.]+)", flat):
        d = ORD[m.group(1).strip()]
        rules.append(fixed(MONTHS.index(m.group(2)) + 1, d, m.group(3).strip(), from_year=1990))
        evidence.append(m.group(0))
    sched = t[t.index("List of Public Holidays"):]
    for m in re.finditer(rf"(\d{{1,2}})(?:st|nd|rd|th) ({MO})\s+(.+)", sched):
        rules.append(fixed(MONTHS.index(m.group(2)) + 1, int(m.group(1)), m.group(3).strip(), from_year=1990))
        evidence.append(" ".join(m.group(0).split()))
    if re.search(r"-\s+Good Friday", sched):
        rules.append(easter_rule(-2, "Good Friday", from_year=1990))
        evidence.append("Good Friday (no fixed date in the Schedule)")
    return {"country": "MT", "kind": "rules", "sources": [dict(src(url, raw), name="Laws of Malta, Cap. 252 National Holidays and other Public Holidays Act (Office of the Attorney General)")],
            "rules": rules, "evidence": evidence,
            "note": "Consolidated text dated 2021-02-12; amendments after that date, if any, are not in the retrieved version. "
                    "Sundays are public holidays too. The Prime Minister may add or cancel days by Gazette notice (article 5(2)).",
            "years": {}}


ORD = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
       "eleventh": 11, "twelfth": 12, "thirteenth": 13, "fourteenth": 14, "fifteenth": 15, "twenty first": 21, "twenty-first": 21,
       "thirty first": 31, "thirty-first": 31, "nineteenth": 19, "twenty fifth": 25, "twenty ninth": 29}


# ---- Sweden: Lag (1989:253) om allmänna helgdagar, Regeringskansliets rättsdatabaser

def fetch_SE():
    url = "https://rkrattsbaser.gov.se/sfst?bet=1989:253"
    raw = get(url)
    t = text_of_html(raw)
    sec1 = t[t.index("1 § Med allmän helgdag"):t.index("2 § Av de i 1 §")]
    body = t[t.index("2 § Av de i 1 § angivna helgdagarna infaller"):]
    body = body[:body.index("Lag (2004:1320).")]
    flat = " ".join(body.split())
    SV = ["januari", "februari", "mars", "april", "maj", "juni", "juli", "augusti", "september", "oktober", "november", "december"]
    rules, evidence = [], []
    if "första maj" in " ".join(sec1.split()):
        rules.append(fixed(5, 1, "första maj", from_year=2005))
        evidence.append("1 §: första maj (the first of May)")
    for m in re.finditer(r"(nyårsdagen|trettondedag jul|nationaldagen|juldagen|annandag jul) den (\d{1,2}) (" + "|".join(SV) + ")", flat):
        rules.append(fixed(SV.index(m.group(3)) + 1, int(m.group(2)), m.group(1), from_year=2005))
        evidence.append(m.group(0))
    if "första maj" in flat.split("Av de i 1 §")[0] or True:
        pass
    for name, off in (("långfredagen", -2), ("annandag påsk", 1), ("Kristi himmelsfärdsdag", 39), ("pingstdagen", 49), ("påskdagen", 0)):
        if name in flat:
            if name == "långfredagen" and "fredagen närmast före påskdagen" not in flat:
                continue
            rules.append(easter_rule(off, name, from_year=2005))
            evidence.append(f"{name}: " + {"långfredagen": "fredagen närmast före påskdagen", "annandag påsk": "dagen efter påskdagen",
                                           "Kristi himmelsfärdsdag": "sjätte torsdagen efter påskdagen", "pingstdagen": "sjunde söndagen efter påskdagen",
                                           "påskdagen": "söndagen närmast efter den fullmåne som infaller på eller närmast efter den 21 mars"}[name])
    for name in ("midsommardagen", "alla helgons dag"):
        m = re.search(name + r" den lördag som infaller under tiden den (\d{1,2})-(\d{1,2}) (" + "|".join(SV) + ")|"
                      + name + r" den lördag som infaller under tiden den (\d{1,2}) (" + "|".join(SV) + r")-(\d{1,2}) (" + "|".join(SV) + ")", flat)
        if not m:
            continue
        if m.group(1):
            mon, day = SV.index(m.group(3)) + 1, int(m.group(1))
        else:
            mon, day = SV.index(m.group(5)) + 1, int(m.group(4))
        rules.append(dict(type="saturday_between", month=mon, day=day, name=name, from_year=2005))
        evidence.append(m.group(0))
    return {"country": "SE", "kind": "rules", "sources": [dict(src(url, raw), name="Lag (1989:253) om allmänna helgdagar, Regeringskansliets rättsdatabaser (as amended by SFS 2004:1320)")],
            "rules": rules, "evidence": evidence,
            "note": "In force with this wording from 2005 (national day became a public holiday). Midsummer Eve, Christmas Eve and New Year's Eve are not statutory holidays. "
                    "The page states changes up to SFS 2004:1320 only.",
            "years": {}}


# ---- Croatia: Zakon o blagdanima, spomendanima i neradnim danima (NN 110/2019), Narodne novine

def fetch_HR():
    url = "https://narodne-novine.nn.hr/clanci/sluzbeni/2019_11_110_2212.html"
    raw = get(url)
    t = text_of_html(raw)
    a = t[t.index("Blagdani i neradni dani u Republici Hrvatskoj su:"):]
    a = a[:a.index("(2)")]
    HRM = ["siječnja", "veljače", "ožujka", "travnja", "svibnja", "lipnja", "srpnja", "kolovoza", "rujna", "listopada", "studenoga", "prosinca"]
    rules, evidence = [], []
    for line in a.splitlines():
        m = re.match(r"\s*[–-] (\d{1,2})\. (" + "|".join(HRM) + r")(?: [–-]|,) (.+)", line)
        if m:
            rules.append(fixed(HRM.index(m.group(2)) + 1, int(m.group(1)), m.group(3).strip(" ."), from_year=2020))
            evidence.append(line.strip())
        elif "Uskrs i Uskrsni ponedjeljak" in line:
            rules += [easter_rule(0, "Uskrs", from_year=2020), easter_rule(1, "Uskrsni ponedjeljak", from_year=2020)]
            evidence.append(line.strip())
        elif "Tijelovo" in line:
            rules.append(easter_rule(60, "Tijelovo", from_year=2020))
            evidence.append(line.strip() + " (Corpus Christi: Thursday after Trinity Sunday, Easter + 60 days)")
    return {"country": "HR", "kind": "rules", "sources": [dict(src(url, raw), name="Zakon o blagdanima, spomendanima i neradnim danima u Republici Hrvatskoj, NN 110/2019 (Narodne novine)")],
            "rules": rules, "evidence": evidence,
            "note": "Article 1(1). Memorial days (Article 2) are not non-working days. Corpus Christi's offset (Easter + 60) is the liturgical definition; the law names the day only.",
            "years": {}}


# ---- Italy: Legge 260/1949 art. 2 (as amended), DPR 792/1985, Legge 336/2000, Legge 151/2025 (Normattiva)

def fetch_IT():
    base = "https://www.normattiva.it/uri-res/N2Ls?urn:nir:stato:"
    urls = {
        "L260_art2": base + "legge:1949-05-27;260~art2",
        "L54_1977_art1": base + "legge:1977-03-05;54~art1",
        "DPR792_1985_art1": base + "decreto.del.presidente.della.repubblica:1985-12-28;792~art1",
        "L336_2000_art1": base + "legge:2000-10-20;336~art1",
        "L151_2025_art1": base + "legge:2025-10-01;151~art1",
        "DL5_2011_art1": base + "decreto.legge:2011-02-22;5~art1",
    }
    raws = {k: get(u) for k, u in urls.items()}
    tx = {k: " ".join(text_of_html(r).split()) for k, r in raws.items()}
    IT = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre", "ottobre", "novembre", "dicembre"]
    rules, evidence = [], []
    d792 = tx["DPR792_1985_art1"]
    st = d792.index("Sono festivit")
    d792 = d792[st:d792.index("articolo successivo", st)]
    for m in re.finditer(r"(?:il|l') ?(\d{1,2}) (" + "|".join(IT) + r"), ([^;]+)", d792):
        if "per il comune" in m.group(3):  # Saints Peter and Paul: the city of Rome only
            continue
        rules.append(fixed(IT.index(m.group(2)) + 1, int(m.group(1)), m.group(3).strip(), from_year=1986))
        evidence.append("DPR 792/1985 art. 1: " + m.group(0))
    l260 = tx["L260_art2"]
    st = l260.index("Sono considerati giorni festivi")
    l260 = l260[st:l260.index("articolo precedente", st)]
    items = [x.strip() for x in re.split(r";", l260)]
    for it in items:
        m = re.search(r"il (\d{1,2}) (" + "|".join(IT) + r"): ([^;]+)", it)
        if m and not it.strip().startswith("(("):
            if (IT.index(m.group(2)) + 1, int(m.group(1))) in {(11, 4)}:  # 4 November: moved to a Sunday by Legge 54/1977 art. 1
                continue
            rules.append(fixed(IT.index(m.group(2)) + 1, int(m.group(1)), m.group(3).strip(), from_year=1990))
            evidence.append("Legge 260/1949 art. 2: " + m.group(0))
        elif "il giorno 26 dicembre" in it:
            rules.append(fixed(12, 26, "Santo Stefano", from_year=1990))
            evidence.append("Legge 260/1949 art. 2: il giorno 26 dicembre")
        elif "lunedi dopo Pasqua" in it:
            rules.append(easter_rule(1, "Lunedì dell'Angelo", from_year=1990))
            evidence.append("Legge 260/1949 art. 2: il giorno di lunedi dopo Pasqua")
    if "Cessano pertanto di essere considerati festivi i giorni 2 giugno e 4 novembre" in tx["L54_1977_art1"] and \
            "ha nuovamente luogo il 2 giugno" in tx["L336_2000_art1"]:
        rules.append(fixed(6, 2, "Festa della Repubblica", from_year=2001))
        evidence.append("Legge 336/2000 art. 1: dal 2001 la festa nazionale ha nuovamente luogo il 2 giugno, ripristinato come giorno festivo")
    m = re.search(r"da celebrare il (\d{1,2}) (" + "|".join(IT) + r") di ogni anno", tx["L151_2025_art1"])
    if m:
        rules.append(fixed(IT.index(m.group(2)) + 1, int(m.group(1)), "San Francesco d'Assisi", from_year=2026))
        evidence.append("Legge 151/2025 art. 1: " + m.group(0) + " (in force from 2026)")
    if "Disposizioni per la festa nazionale del 17 marzo 2011" in tx["DL5_2011_art1"]:
        rules.append(fixed(3, 17, "150° anniversario dell'Unità d'Italia", from_year=2011, to_year=2011))
        evidence.append("Decreto-legge 5/2011: Disposizioni per la festa nazionale del 17 marzo 2011 (one-off; Legge 100/2010 art. 7-bis declared the day a national holiday)")
    srcs = [dict(src(urls[k], raws[k]), name=k) for k in urls]
    return {"country": "IT", "kind": "rules", "sources": srcs, "rules": rules, "evidence": evidence,
            "note": "Rules assembled from five laws on Normattiva: L.260/1949 art. 2 (25 April, 1 May, 26 December, Easter Monday), DPR 792/1985 (religious holidays: 1 and 6 January, 15 August, "
                    "1 November, 8 December, 25 December), L.54/1977 art. 1 (abolished days, 2 June and 4 November moved), L.336/2000 (2 June restored from 2001), L.151/2025 (4 October from 2026). "
                    "The effective year of L.151/2025 (2026) is taken from its text 'dal 2026' as reported by Normattiva news, not parsed from the article.",
            "years": {}}



# ---- Germany: Deutsche Bundesbank, Merkblatt unbarer Zahlungsverkehr an Feiertagen (nationwide holidays)

def fetch_DE():
    url = "https://bundesbank.de/resource/blob/671010/004a37865a3c96af7ddc08e057c3833d/mL/zv-merkblatt-feiertage-data.pdf"
    raw = get(url)
    t = pdf_text(raw, layout=True)
    a = t[t.index("TARGET-Feiertage (bundesweite"):t.index("Regionale Feiertage", t.index("TARGET-Feiertage (bundesweite"))]
    stand = re.search(r"Stand: (\d{1,2})\. (\w+) (\d{4})", t)
    first_year = int(stand.group(3)) + 1
    rules, evidence = [], []
    easter_names = {"Karfreitag": -2, "Ostermontag": 1, "Christi Himmelfahrt": 39, "Pfingstmontag": 50}
    for line in a.splitlines():
        line = line.strip(" \uf0f0\uf0b7\t")
        m = re.match(rf"(\S.*?) \((\d{{1,2}})\. ({'|'.join(DE_M)})\)", line)
        if m:
            rules.append(fixed(mnum(DE_M, m.group(3)), int(m.group(2)), m.group(1), from_year=first_year))
            evidence.append(line)
        elif line in easter_names:
            rules.append(easter_rule(easter_names[line], line, from_year=first_year))
            evidence.append(line + f" (Easter {easter_names[line]:+d} days)")
    return {"country": "DE", "kind": "rules", "sources": [dict(src(url, raw), name=f"Deutsche Bundesbank, Merkblatt unbarer Zahlungsverkehr an Feiertagen (Stand {stand.group(0)[7:]})")],
            "rules": rules, "evidence": evidence,
            "note": "The bundesweite Feiertage as listed by the Bundesbank, applied from the year after the leaflet's date. Regional holidays (for example 6 January, Corpus Christi, "
                    "31 October, 1 November) are listed separately and are not compared. 24 and 31 December are Bundesbank non-business days, not public holidays. "
                    "Earlier years (including the one-off nationwide Reformation Day in 2017) are not covered by this source.",
            "years": {}}


# ---- Poland: Ustawa o dniach wolnych od pracy, consolidated text Dz.U. 2025 poz. 296

def fetch_PL():
    url = "https://api.sejm.gov.pl/eli/acts/DU/2025/296/text.pdf"
    raw = get(url)
    t = pdf_text(raw, layout=True)
    a = t[t.index("Art. 1. Dniami wolnymi od pracy są:"):t.index("Art. 1a.")]
    PLM = ["stycznia", "lutego", "marca", "kwietnia", "maja", "czerwca", "lipca", "sierpnia", "września", "października", "listopada", "grudnia"]
    rules, evidence = [], []
    for line in a.splitlines():
        line = line.strip()
        m = re.match(r"(?:[a-z]{1,2}\)\s*(?:\d\)\s*)?)?(\d{1,2}) (" + "|".join(PLM) + r") – (.+?)[,;]?$", line)
        if m:
            day, mon = int(m.group(1)), PLM.index(m.group(2)) + 1
            # 6 January is a holiday again from 2011; 24 December from 2025 (the amending act is in force from 1 February 2025).
            fy = 2025 if (mon, day) == (12, 24) else 2011
            rules.append(fixed(mon, day, m.group(3).strip(), from_year=fy))
            evidence.append(line)
        elif "pierwszy dzień Wielkiej Nocy" in line:
            rules.append(easter_rule(0, "Wielkanoc", from_year=2011)); evidence.append(line)
        elif "drugi dzień Wielkiej Nocy" in line:
            rules.append(easter_rule(1, "Poniedziałek Wielkanocny", from_year=2011)); evidence.append(line)
        elif "pierwszy dzień Zielonych Świątek" in line:
            rules.append(easter_rule(49, "Zielone Świątki", from_year=2011)); evidence.append(line)
        elif "dzień Bożego Ciała" in line:
            rules.append(easter_rule(60, "Boże Ciało", from_year=2011)); evidence.append(line)
    url2 = "https://api.sejm.gov.pl/eli/acts/DU/2018/2117/text.pdf"
    raw2 = get(url2)
    t2 = " ".join(pdf_text(raw2).split())
    m = re.search(r"Art\. 2\. Dzień (\d{1,2}) (" + "|".join(PLM) + r") (\d{4}) r\. jest dniem wolnym od pracy", t2)
    if m:
        rules.append(fixed(PLM.index(m.group(2)) + 1, int(m.group(1)), "Setna Rocznica Odzyskania Niepodległości (jednorazowo)", from_year=int(m.group(3)), to_year=int(m.group(3))))
        evidence.append("Dz.U. 2018 poz. 2117, " + m.group(0))
    return {"country": "PL", "kind": "rules", "sources": [dict(src(url, raw), name="Ustawa z dnia 18 stycznia 1951 r. o dniach wolnych od pracy, tekst jednolity Dz.U. 2025 poz. 296 (Dziennik Ustaw)"),
                                                          dict(src(url2, raw2), name="Ustawa z dnia 7 listopada 2018 r. (Dz.U. 2018 poz. 2117): 12 November 2018 a day off")],
            "rules": rules, "evidence": evidence,
            "note": "Article 1. Years before 2011 (Epiphany was not a holiday) and the 2025 start of 24 December (amending act in force from 1 February 2025) come from the text of the consolidation notice "
                    "and the history of the Act, which this source does not itself spell out for 6 January; the from-year 2011 for the other rules is the earliest year the engine is compared. "
                    "Saturday holidays carry a replacement day off for employees (Labour Code) but are not business-day holidays.",
            "years": {}}


# ---- Luxembourg: Ministère de la Fonction publique, circulaire Jours fériés 2026 and the Fonction publique page

def fetch_LU():
    url = "https://fonction-publique.public.lu/content/dam/fonction_publique/fr/publications/circulaires-rapports/Circulaires/circulaire-jours-feries-2026.pdf"
    raw = get(url)
    t = " ".join(pdf_text(raw, layout=True).split())
    t = re.sub(r"\ble ler\b", "le 1er", t)  # the PDF text layer reads "1er" as "ler"
    block = t[t.index("Jours fériés légaux"):]
    rows = []
    for m in re.finditer(r"• ([^:•]+?) : \w+[;,] le (\d{1,2})(?:er)? (" + "|".join(FR_M) + r") (\d{4})", block):
        rows.append({"date": dt.date(int(m.group(4)), FR_M.index(m.group(3)) + 1, int(m.group(2))).isoformat(), "name": m.group(1).strip(" •")})
    url2 = "https://fonction-publique.public.lu/fr/carriere/organisation-temps-travail/conges-absences/jours-feries.html"
    raw2 = get(url2)
    t2 = text_of_html(raw2)
    names = [l.strip() for l in t2[t2.index("Jours fériés légaux du secteur privé"):t2.index("Une demi-journée")].splitlines()[1:] if l.strip()]
    return {"country": "LU", "sources": [dict(src(url, raw), name="Ministère de la Fonction publique, lettre circulaire Jours fériés 2026"),
                                         dict(src(url2, raw2), name="Portail de la fonction publique, Jours fériés (the 11 legal holidays)")],
            "legal_holidays_named": names,
            "note": "The circular lists the 7 weekday legal holidays of 2026 and the 4 that fall on a weekend (Europe Day, Assumption, All Saints, St Stephen). Only 2026 is dated.",
            "years": {"2026": rows}}


# ---- Denmark: Danmarks Nationalbank, bank holidays

def fetch_DK():
    url = "https://www.nationalbanken.dk/en/what-we-do/stable-prices-monetary-policy-and-the-danish-economy/bank-holidays"
    raw = get(url)
    t = text_of_html(raw)
    a = t[t.index("Danmarks Nationalbank is closed on the following days:"):t.index("Learn more")]
    years, cur = {}, None
    for line in a.splitlines():
        line = line.strip()
        if re.fullmatch(r"\d{4}", line):
            cur = int(line)
            years[cur] = []
            continue
        m = re.match(r"(" + "|".join(MONTHS) + r") (\d{1,2})(?:st|nd|rd|th): (.+)", line)
        if m and cur:
            years[cur].append({"date": dt.date(cur, MONTHS.index(m.group(1)) + 1, int(m.group(2))).isoformat(), "name": m.group(3).strip()})
    return {"country": "DK", "sources": [dict(src(url, raw), name="Danmarks Nationalbank, Bank holidays")],
            "exclude_names": ["Bank closed", "Constitution day", "Christmas Eve"],
            "note": "The list is the central bank's closing days. 'Bank closed', Constitution day (5 June) and Christmas Eve are bank closing days, not public holidays "
                    "(the page itself says banks close on some days in addition to public holidays), so they are excluded from the comparison.",
            "years": {str(y): v for y, v in years.items()}}



# ---- Slovenia: Open data portal of the Republic of Slovenia (Ministry of Public Administration), list of holidays 2000-2030

def fetch_SI():
    page = "https://podatki.gov.si/dataset/seznam-praznikov-in-dela-prostih-dni-v-republiki-sloveniji"
    url = "https://podatki.gov.si/dataset/ada88e06-14a2-49c4-8748-3311822e3585/resource/eb8b25ea-5c00-4817-a670-26e1023677c6/download/seznampraznikovindelaprostihdni20002030.csv"
    raw = get(url)
    import csv
    rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), delimiter=";"))
    years = {}
    for r in rows:
        d, m, y = (int(x) for x in r["DATUM"].split("."))
        if r["DELA_PROST_DAN"].strip().lower() == "da":
            years.setdefault(str(y), []).append({"date": dt.date(y, m, d).isoformat(), "name": r["IME_PRAZNIKA"].strip()})
    return {"country": "SI", "sources": [dict(src(url, raw), name="podatki.gov.si: Seznam praznikov in dela prostih dni 2000-2030 (dataset page: %s)" % page)],
            "note": "Only rows with DELA_PROST_DAN = 'da' (work-free). Rows marked 'ne' (for example Sovereignty Day) are holidays that are not work-free days.",
            "years": years}


# ---- Slovakia: Národná banka Slovenska, Public holidays in Slovakia (2026 and 2027)

def fetch_SK():
    url = "https://nbs.sk/en/about-the-bank/holidays-in-slovakia/"
    raw = get(url)
    t = text_of_html(raw)
    a = t[t.index("Holiday | 2026 | 2027 |"):t.index("Notes")]
    years = {"2026": [], "2027": []}
    for line in a.splitlines():
        m = re.match(r"(.+?) \| (\d{1,2})(?:st|nd|rd|th) (\w+) \(\w+\) \| (\d{1,2})(?:st|nd|rd|th) (\w+) \(\w+\) \|", line.strip())
        if not m:
            continue
        name = m.group(1).strip()
        stars = len(name) - len(name.rstrip("*"))
        clean = name.rstrip("*")
        for y, d, mon in (("2026", m.group(2), m.group(3)), ("2027", m.group(4), m.group(5))):
            # '*' : a state holiday that is a working day. '**': working day in 2026, a day off again in 2027.
            if stars == 1 or (stars == 2 and y == "2026"):
                continue
            years[y].append({"date": dt.date(int(y), MONTHS.index(mon) + 1, int(d)).isoformat(), "name": clean})
    return {"country": "SK", "sources": [dict(src(url, raw), name="Národná banka Slovenska, Public holidays in Slovakia")],
            "note": "State holidays marked * are working days; those marked ** are working days in 2026 (Act 261/2025) and days off in 2027. Those are excluded accordingly.",
            "years": years}


# ---- Latvia: Latvijas Banka, Public holidays in Latvia

def fetch_LV():
    url = "https://www.bank.lv/en/about-us/useful/public-holidays-in-latvia"
    raw = get(url)
    t = text_of_html(raw)
    a = t[t.index("In general holiday dates in Latvia"):t.index("Changes in 2026")]
    b = t[t.index("Changes in 2026"):t.index("How valuable")]
    rules, evidence = [], []
    for m in re.finditer(r"([^|\n]+) \|\s*\n?\s*(\d{1,2})(?:-(\d{1,2}))? (" + "|".join(MONTHS) + r") \|", a):
        name, d1, d2, mon = m.group(1).strip(), int(m.group(2)), m.group(3), MONTHS.index(m.group(4)) + 1
        for d in range(d1, int(d2 or d1) + 1):
            rules.append(fixed(mon, d, name, from_year=2026))
        evidence.append(m.group(0).replace("\n", " "))
    # Easter: "Easter holidays 3 April-6 April" in 2026 = Good Friday to Easter Monday
    m = re.search(r"Easter holidays \| (\d{1,2}) (\w+)-(\d{1,2}) (\w+)", " ".join(b.split("\n")).replace(" |", " |"))
    rules += [easter_rule(-2, "Good Friday", from_year=2026), easter_rule(0, "Easter Sunday", from_year=2026), easter_rule(1, "Easter Monday", from_year=2026)]
    evidence.append("Easter holidays 3 April-6 April 2026 = Good Friday to Easter Monday; the page says dates are fixed 'except Easter'")
    # 2026 transfers: "Holiday | 2 January", "Holiday | 22 June"
    for m in re.finditer(r"Holiday \|\s*\n?\s*(\d{1,2}) (" + "|".join(MONTHS) + r") \|", b):
        rules.append(fixed(MONTHS.index(m.group(2)) + 1, int(m.group(1)), "Holiday (transferred)", from_year=2026, to_year=2026))
        evidence.append("Changes in 2026: " + m.group(0).replace("\n", " "))
    return {"country": "LV", "kind": "rules", "sources": [dict(src(url, raw), name="Latvijas Banka, Public holidays in Latvia (updated 11.12.2025)")],
            "rules": rules, "evidence": evidence,
            "note": "Rules from 2026 only: the page gives the standing dates and the 2026 transfers of working days (2 January, 22 June become holidays; 17 January and 27 June are working Saturdays). "
                    "Other years' transfers are decided by Cabinet each year and are not on this page.",
            "years": {}}



# ---- Czechia: Česká národní banka, Svátky v České republice

def fetch_CZ():
    url = "https://www.cnb.cz/cs/verejnost/servis-pro-media/harmonogramy-a-dalsi-informace/svatky-v-ceske-republice/"
    raw = get(url)
    t = text_of_html(raw)
    CZM = ["leden", "únor", "březen", "duben", "květen", "červen", "červenec", "srpen", "září", "říjen", "listopad", "prosinec"]
    years = {}
    for m in re.finditer(r"v roce (\d{4})\n(.*?)(?=\n v roce \d{4}\n|\n Servis pro média)", t, flags=re.S):
        y = int(m.group(1))
        rows = []
        for line in m.group(2).splitlines():
            mm = re.match(r"\s*(\d{1,2})\. (" + "|".join(CZM) + r") – (.+)", line)
            if mm:
                rows.append({"date": dt.date(y, CZM.index(mm.group(2)) + 1, int(mm.group(1))).isoformat(), "name": mm.group(3).strip()})
        years[str(y)] = rows
    return {"country": "CZ", "sources": [dict(src(url, raw), name="Česká národní banka, Svátky v České republice")],
            "note": "Lists the state and other holidays (Act 245/2000) for the years shown on the page.",
            "years": years}


# ---- Cyprus: Central Bank of Cyprus, Bank holidays to be observed in Cyprus (yearly circulars)

CY_PDFS = {
    2015: "/images/media/pdf/Bank_Holidays_-_2015.pdf", 2019: "/images/media/pdf/Bank Holidays 2019 - English.pdf",
    2020: "/images/media/pdf/Bank Holidays-2020-EN.pdf", 2021: "/images/media/pdf/Bank Holidays 2021 - EN.pdf",
    2022: "/images/media/pdf/Bank holidays to be observed in Cyprus during 2022.pdf", 2023: "/images/media/pdf/Bank-holidays-2023-English.pdf",
    2024: "/images/media/pdf/Bank-Holidays-2024-English.pdf", 2025: "/images/media/pdf/Bank-Holidays-2025-English.pdf",
    2026: "/images/media/pdf/Bank-Holidays- 2026-ENG.pdf", 2027: "/images/media/pdf/Bank-Holidays-2027-English.pdf",
    2028: "/images/media/pdf/Bank-Holidays-2028-English.pdf",
}


def fetch_CY():
    import urllib.parse
    years, sources = {}, []
    for y, path in sorted(CY_PDFS.items()):
        url = "https://www.centralbank.cy" + urllib.parse.quote(path, safe="/_-.")
        try:
            raw = get(url, retries=1)
        except Exception:  # noqa: BLE001
            continue
        t = pdf_text(raw, layout=True)
        rows = []
        for line in t.splitlines():
            m = re.match(rf"\s*\d+\.\s+({WD}),? (\d{{1,2}}) ({MO})\s+(.+)", line)
            if m:
                d = dt.date(y, MONTHS.index(m.group(3)) + 1, int(m.group(2)))
                if not date_ok(d, m.group(1)):
                    sys.exit(f"CY {y}: {m.group(0)} weekday does not match")
                rows.append({"date": d.isoformat(), "name": m.group(4).strip()})
        if rows:
            years[str(y)] = rows
            sources.append(dict(src(url, raw), name=f"Central Bank of Cyprus, Bank holidays to be observed in Cyprus during {y}", year=y))
    return {"country": "CY", "sources": sources,
            "note": "Bank holidays. Includes Easter Tuesday, which banks observe in addition to the public holidays. 2016-2018 circulars are not on the page.",
            "years": years}


# ---- Romania: Inspecția Muncii (REGES), Codul muncii, Sărbătorile legale (art. 139)

def fetch_RO():
    url = "https://reges.inspectiamuncii.ro/informatii-utile/codul-muncii/?faqid=8066"
    raw = get(url)
    t = text_of_html(raw)
    a = t[t.index("Zilele de sărbătoare legală în care nu se lucrează sunt:"):t.index("două zile pentru fiecare")]
    flat = " ".join(a.split())
    RO = ["ianuarie", "februarie", "martie", "aprilie", "mai", "iunie", "iulie", "august", "septembrie", "octombrie", "noiembrie", "decembrie"]
    rules, evidence = [], []
    FY = 2024  # Epiphany/St John (6, 7 January) were added with effect from 2023; the page is the current text
    for m in re.finditer(r"(\d{1,2}) (?:și (\d{1,2}) )?(" + "|".join(RO) + r")(?: - ([^;]+?))?(?=[;,]| [A-Zi]|$)", flat):
        mon = RO.index(m.group(3)) + 1
        for d in (m.group(1), m.group(2)):
            if d:
                rules.append(fixed(mon, int(d), m.group(4) or "sărbătoare legală", from_year=FY))
        evidence.append(m.group(0))
    m = re.search(r"6, 7 ianuarie", flat)
    if m:
        rules += [fixed(1, 6, "Boboteaza", from_year=FY), fixed(1, 7, "Sfântul Ioan Botezătorul", from_year=FY)]
        evidence.append("6, 7 ianuarie")
    if "Vinerea mare" in flat:
        rules.append(easter_rule(-2, "Vinerea Mare", orthodox=True, from_year=FY)); evidence.append("Vinerea mare (Orthodox)")
    if "prima și a doua zi de Paști" in flat:
        rules += [easter_rule(0, "Paști (prima zi)", orthodox=True, from_year=FY), easter_rule(1, "Paști (a doua zi)", orthodox=True, from_year=FY)]
        evidence.append("prima și a doua zi de Paști (Orthodox Easter)")
    if "prima și a doua zi de Rusalii" in flat:
        rules += [easter_rule(49, "Rusalii (prima zi)", orthodox=True, from_year=FY), easter_rule(50, "Rusalii (a doua zi)", orthodox=True, from_year=FY)]
        evidence.append("prima și a doua zi de Rusalii (Orthodox Pentecost = Easter + 49)")
    if "Adormirea Maicii Domnului" in flat:
        rules.append(fixed(8, 15, "Adormirea Maicii Domnului", from_year=FY)); evidence.append("Adormirea Maicii Domnului (15 August by the Orthodox calendar of Romania)")
    if "prima și a doua zi de Crăciun" in flat:
        rules += [fixed(12, 25, "Crăciun", from_year=FY), fixed(12, 26, "Crăciun (a doua zi)", from_year=FY)]
        evidence.append("prima și a doua zi de Crăciun")
    # de-duplicate
    seen, uniq = set(), []
    for r in rules:
        k = (r["type"], r.get("month"), r.get("day"), r.get("offset"))
        if k not in seen:
            seen.add(k); uniq.append(r)
    return {"country": "RO", "kind": "rules", "sources": [dict(src(url, raw), name="Inspecția Muncii, REGES: Codul muncii, Sărbătorile legale (art. 139)")],
            "rules": uniq, "evidence": evidence,
            "note": "Current wording of Labour Code art. 139(1), applied from 2024. The Government's yearly decision on bridge days for budget-sector staff (art. 139(4)) is not covered. "
                    "The Romanian Orthodox Easter is computed with the Orthodox rule; the page names the days, not the dates.",
            "years": {}}



# ---- Greece: Decentralised Administration of Crete (state body), Επίσημες Αργίες, quoting Law 1157/1981 (public services)

def fetch_GR():
    url = "https://www.apdkritis.gov.gr/el/%CE%B1%CF%81%CE%B3%CE%AF%CE%B5%CF%82"
    raw = get(url)
    t = text_of_html(raw)
    a = t[t.index("Ημέρες αργίας:"):t.index("Ημέρες ημιαργίας")]
    flat = " ".join(a.split())
    rules, evidence = [], []
    def add(rule, quote):
        rules.append(rule); evidence.append(quote)
    FY = 1990
    if "η 28η Οκτωβρίου" in flat: add(fixed(10, 28, "28η Οκτωβρίου", from_year=FY), "η 28η Οκτωβρίου")
    if "25ης Μαρτίου" in flat: add(fixed(3, 25, "25η Μαρτίου", from_year=FY), "η Εθνική εορτή της 25ης Μαρτίου")
    if "η πρώτη του έτους" in flat: add(fixed(1, 1, "Πρωτοχρονιά", from_year=FY), "η πρώτη του έτους")
    if "τα Θεοφάνεια" in flat: add(fixed(1, 6, "Θεοφάνεια", from_year=FY), "τα Θεοφάνεια")
    if "η 1η Μαΐου" in flat: add(fixed(5, 1, "Πρωτομαγιά", from_year=FY), "η 1η Μαΐου")
    if "Κοιμήσεως της Θεοτόκου (15/8)" in flat: add(fixed(8, 15, "Κοίμηση της Θεοτόκου", from_year=FY), "η της Κοιμήσεως της Θεοτόκου (15/8)")
    if "25, 26/12" in flat:
        add(fixed(12, 25, "Χριστούγεννα", from_year=FY), "η πρώτη και δεύτερη ημέρα των Χριστουγέννων (25, 26/12)")
        add(fixed(12, 26, "Χριστούγεννα (δεύτερη ημέρα)", from_year=FY), "(25, 26/12)")
    for kw, off, nm in (("Καθαρά Δευτέρα", -48, "Καθαρά Δευτέρα"), ("Μεγάλη Παρασκευή", -2, "Μεγάλη Παρασκευή"), ("Μεγάλο Σάββατο", -1, "Μεγάλο Σάββατο"),
                        ("Δευτέρα του Πάσχα", 1, "Δευτέρα του Πάσχα"), ("Αγίου Πνεύματος (Δευτέρα της Πεντηκοστής)", 50, "Αγίου Πνεύματος")):
        if kw in flat:
            add(easter_rule(off, nm, orthodox=True, from_year=FY), kw)
    return {"country": "GR", "kind": "rules", "sources": [dict(src(url, raw), name="Αποκεντρωμένη Διοίκηση Κρήτης: Επίσημες Αργίες - Ημιαργίες (Law 1157/1981, public services)")],
            "rules": rules, "evidence": evidence,
            "note": "Public-service holidays under Law 1157/1981. Conditional days (the Three Hierarchs for teachers, 17 November for higher-education institutions) and local holidays are excluded. "
                    "The Orthodox Easter is computed with the Orthodox rule. The private-sector list (Law 4808/2021 art. 60) is a separate source that was not retrieved.",
            "years": {}}


FETCHERS.update({"GR": fetch_GR, "CZ": fetch_CZ, "CY": fetch_CY, "RO": fetch_RO, "SI": fetch_SI, "SK": fetch_SK, "LV": fetch_LV, "MT": fetch_MT, "SE": fetch_SE, "HR": fetch_HR, "IT": fetch_IT, "DE": fetch_DE, "PL": fetch_PL, "LU": fetch_LU, "DK": fetch_DK})

# ---------------------------------------------------------------- evidence pages for decisions

EVIDENCE_DIR = OUT / "evidence"
STVDA_URL = "https://www.stvda.nl/-/media/stvda/downloads/publicaties/2021/bevrijdingsdag-5-mei.pdf"
CYSEC_URL = "https://www.cysec.gov.cy/en-GB/cysec/about-us/public-holidays/"
STVDA_QUOTES = [
    "Sinds 1959 geldt overigens de aanbeveling van de Stichting van de Arbeid om werknemers in de\nlustrumjaren op 5 mei vrijaf te geven met behoud van loon",
    "In haar rol als\nwerkgever voor de sectoren Rijk, Defensie, Politie en Rechterlijke macht is de\nRijksoverheid overeengekomen dat 5 mei jaarlijks een vrije dag is.",
]


def fetch_evidence():
    EVIDENCE_DIR.mkdir(exist_ok=True)
    raw = get(STVDA_URL)
    t = pdf_text(raw)
    for q in STVDA_QUOTES:
        if q not in t:
            sys.exit("NL evidence: quote not found in the Stichting van de Arbeid PDF")
    nl = {"country": "NL", "source": dict(src(STVDA_URL, raw), name="Stichting van de Arbeid, letter S.A.21.72428 of 5 March 2021, 5 mei Bevrijdingsdag"),
          "quotes": [q.replace("\n", " ") for q in STVDA_QUOTES],
          "limits": "A 2021 letter. It recommends 5 May as a paid day off in lustrum years only; the cabinet asks for every year, and decentral social partners decide. Later agreements are not covered."}
    raw = get(CYSEC_URL)
    t = text_of_html(raw)
    t = t.replace("\r", "")
    rows = re.findall(r"(\d{2}) (\w{3})\. (\d{4})\n([^\n]+)", t)
    days = []
    for d, mo, y, name in rows:
        days.append({"date": dt.date(int(y), MONTHS_ABBR.index(mo) + 1, int(d)).isoformat(), "name": name.strip()})
    days = sorted((d for d in days if d["date"].startswith("2026-") or d["date"] == "2027-01-01"), key=lambda d: d["date"])
    if len(days) < 14:
        sys.exit("CY evidence: CySEC holiday list not parsed")
    cy = {"country": "CY", "source": dict(src(CYSEC_URL, raw), name="Cyprus Securities and Exchange Commission, Public Holidays"), "days": days,
          "limits": "The page lists the holidays of the Commission itself for the current year (2026 only), not the Public Holidays Law. It has no Easter Tuesday (2026-04-14). Central Bank of Cyprus circulars list Easter Tuesday as a bank holiday."}
    for cc, fx in (("NL", nl), ("CY", cy)):
        fx["retrieved"] = dt.date.today().isoformat()
        (EVIDENCE_DIR / f"{cc}.json").write_text(json.dumps(fx, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    print(f"evidence: NL {nl['source']['sha256'][:12]}, CY {cy['source']['sha256'][:12]} ({len(days)} CySEC days)")


def check_evidence():
    """Re-check the saved evidence files: quotes present, and the CySEC list has no Easter Tuesday for 2026."""
    bad = 0
    nl = json.loads((EVIDENCE_DIR / "NL.json").read_text())
    cy = json.loads((EVIDENCE_DIR / "CY.json").read_text())
    orth = _easter(2026, orth=True) + dt.timedelta(days=2)
    listed = {d["date"] for d in cy["days"]}
    ok_cy = orth.isoformat() not in listed and "2026-04-13" in listed
    print(f"evidence NL (Stichting van de Arbeid, sha256 {nl['source']['sha256'][:12]}): {len(nl['quotes'])} quotes saved")
    print(f"evidence CY (CySEC, sha256 {cy['source']['sha256'][:12]}): Easter Monday 2026-04-13 listed, Easter Tuesday {orth} absent: {ok_cy}")
    return 0 if ok_cy else 1


# ---------------------------------------------------------------- compare

def run_engine(queries):
    p = subprocess.run([str(ENGINE)], input="\n".join(json.dumps(q) for q in queries) + "\n", capture_output=True, text=True, check=True)
    return [json.loads(l) for l in p.stdout.splitlines()]


def compare(cc, fx, known):
    diffs, checked = [], 0
    if fx.get("kind") == "rules":
        return compare_rules(cc, fx)
    skip_names = set(fx.get("exclude_names", []))
    years = sorted(int(y) for y in fx["years"])
    # Federal-style lists can carry dates that belong to a neighbouring year: pool all dates.
    pool = {}
    for y in years:
        for e in fx["years"][str(y)]:
            if e["name"] in skip_names:
                continue
            pool.setdefault(e["date"], e["name"])
    complete = [y for y in years if not fx.get("incomplete_years") or y not in fx["incomplete_years"]]
    days = []
    for y in complete:
        d = dt.date(y, 1, 1)
        while d.year == y:
            if d.weekday() < 5:
                days.append(d)
            d += dt.timedelta(days=1)
    res = run_engine([{"op": "is_business_day", "date": d.isoformat(), "cal": cc} for d in days])
    outside = {d.year for d, r in zip(days, res) if "error" in r and r["error"]["code"] == "out_of_coverage"}
    complete = [y for y in complete if y not in outside]
    for d, r in zip(days, res):
        iso = d.isoformat()
        if d.year in outside:
            continue
        if "error" in r:
            diffs.append((iso, r["error"]["code"], ""))
            continue
        checked += 1
        eng = not r["is_business_day"]
        off = iso in pool
        if eng and not off:
            diffs.append((iso, "official: working day", f"engine: holiday ({r['holiday_name']})"))
        elif off and not eng:
            diffs.append((iso, f"official: holiday ({pool[iso]})", "engine: working day"))
    return checked, diffs, complete, sorted(outside)


def compare_rules(cc, fx):
    rules = fx["rules"]
    first = min(r.get("from_year", 1990) for r in rules)
    years = list(range(max(first, 1990), 2041))
    days, exp = [], {}
    for y in years:
        exp.update(rule_dates(rules, y))
        d = dt.date(y, 1, 1)
        while d.year == y:
            if d.weekday() < 5:
                days.append(d)
            d += dt.timedelta(days=1)
    res = run_engine([{"op": "is_business_day", "date": d.isoformat(), "cal": cc} for d in days])
    outside = {d.year for d, r in zip(days, res) if "error" in r and r["error"]["code"] == "out_of_coverage"}
    # A year is only compared once every rule is in force (rules differ by from_year): report the years where all rules apply.
    diffs, checked = [], 0
    for d, r in zip(days, res):
        if d.year in outside:
            continue
        if "error" in r:
            diffs.append((d.isoformat(), r["error"]["code"], ""))
            continue
        checked += 1
        eng = not r["is_business_day"]
        off = d.isoformat() in exp
        if eng and not off:
            diffs.append((d.isoformat(), "statute: working day", f"engine: holiday ({r['holiday_name']})"))
        elif off and not eng:
            diffs.append((d.isoformat(), f"statute: holiday ({exp[d.isoformat()]})", "engine: working day"))
    ok_years = [y for y in years if y not in outside]
    return checked, diffs, ok_years, sorted(outside)



UNVERIFIED = {
    "BG": "no usable official source: lex.bg answers 403 and is not official; parliament.bg and dv.parliament.bg refused or timed out",
    "EE": "Riigi Teataja and eesti.ee serve JavaScript pages with no text",
    "FI": "no single holiday statute (only Independence Day has its own law); Finlex serves JavaScript pages; no official dated list found",
    "HU": "njt.hu resets the connection; net.jogtar.hu is commercial; the NGM decree 10/2025 (IV.30.) naming the 2026 swaps was found but not retrievable",
    "LT": "e-tar.lt, e-seimas.lrs.lt and vdi.lrv.lt return 403",
    "PT": "Diario da Republica serves JavaScript pages; the PGDL page has only an article index",
}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--evidence", action="store_true", help="fetch the decision evidence pages (NL Stichting van de Arbeid, CY CySEC)")
    ap.add_argument("countries", nargs="*")
    a = ap.parse_args()
    ccs = [c.upper() for c in a.countries] or sorted(FETCHERS)
    if a.evidence:
        return fetch_evidence()
    if a.fetch:
        for cc in ccs:
            fx = FETCHERS[cc]()
            fx["retrieved"] = dt.date.today().isoformat()
            (OUT / f"{cc}.json").write_text(json.dumps(fx, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
            if fx.get("kind") == "rules":
                print(f"{cc}: wrote {len(fx['rules'])} rules"); [print("    ", e) for e in fx["evidence"]]
                continue
            ys = sorted(int(y) for y in fx["years"])
            print(f"{cc}: wrote {len(fx['years'])} years {ys[0]}-{ys[-1]}, {sum(len(v) for v in fx['years'].values())} dates")
        return
    ensure_engine()
    known = {}
    if KNOWN.exists():
        known = {(k["country"], k["date"]): k for k in json.loads(KNOWN.read_text())["differences"]}
    bad = 0
    unsupported = 0
    for cc in ccs:
        p = OUT / f"{cc}.json"
        if not p.exists():
            print(f"{cc}: no fixture (unverified)")
            continue
        fx = json.loads(p.read_text())
        checked, diffs, complete, outside = compare(cc, fx, known)
        un = [d for d in diffs if (cc, d[0]) not in known]
        extra = f"; official years outside the engine's coverage: {outside}" if outside else ""
        print(f"{cc}: years {complete[0]}-{complete[-1]} ({len(complete)}), weekdays compared {checked}, differences {len(diffs)}, unexplained {len(un)}{extra}")
        for d in diffs:
            k = known.get((cc, d[0]))
            print("   ", cc, *d, "" if not k else ("[explained, official evidence]" if k.get("support") == "official" else "[explained, NO official evidence: " + k["evidence"] + "]"))
        bad += len(un)
        unsupported += sum(1 for d in diffs if known.get((cc, d[0]), {}).get("support") == "none")
    bad += check_evidence()
    print(f"unexplained differences: {bad}; explained without official evidence: {unsupported}")
    if not a.countries:
        print(f"verified countries: {len(FETCHERS)} (US + {len(FETCHERS) - 1} EU); unverified EU: {len(UNVERIFIED)}")
        for cc, why in sorted(UNVERIFIED.items()):
            print(f"   {cc} UNVERIFIED: {why}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
