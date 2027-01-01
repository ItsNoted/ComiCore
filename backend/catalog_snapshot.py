"""Read-only local listing catalog. No provider calls or download actions."""
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
import re
import sqlite3
import unicodedata

KINDS = ("Single issue", "Bundle", "Collection", "Weekly pack", "Fan-made", "Other")
CATEGORIES = ("Marvel", "DC", "Other")
PAGE_SIZE = 24


def key(value):
    value = re.sub(r"\s*&\s*", " and ", str(value or ""))
    return "".join(c for c in unicodedata.normalize("NFKD", value).casefold() if c.isalnum())


def number(value):
    match = re.fullmatch(r"0*(\d+)(?:\.(\d+))?", str(value or "").strip())
    if not match:
        return None
    return str(int(match[1])) + ("." + match[2].rstrip("0") if match[2] and match[2].rstrip("0") else "")


def series_title(title, issue, year):
    match = re.fullmatch(r"(.+?)\s+#\s*(\d+(?:\.\d+)?)\s*\(((?:18|19|20)\d{2})\)", title)
    if match and issue and number(match[2]) == issue and year == int(match[3]):
        return match[1].strip()
    return None


@lru_cache(maxsize=1)
def load_snapshot(path, stamp):
    # Immutable snapshot is replaced atomically; mtime invalidates this cache.
    with sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro&immutable=1", uri=True) as c:
        c.row_factory = sqlite3.Row
        rows = c.execute("SELECT title,posted,category,kind,number,year,normalized,page FROM listing ORDER BY posted DESC, title COLLATE NOCASE, page").fetchall()
    groups = {}
    for row in rows:
        issue = number(row["number"])
        base = series_title(row["title"], issue, row["year"]) if row["kind"] == "Single issue" else None
        title = base or row["title"]
        # These are source title/year groups, not verified publisher volumes.
        group_key = (row["category"], exact_title(base), row["year"]) if base else ("listing", row["page"])
        if group_key not in groups:
            groups[group_key] = {"title": title, "category": row["category"], "kind": row["kind"], "year": row["year"],
                                 "posted": row["posted"], "grouped": bool(base), "rows": []}
        g = groups[group_key]
        ownership = (row["category"], exact_title(base), issue, row["year"]) if base and row["category"] in ("Marvel","DC") else None
        g["rows"].append({"title": row["title"], "number": issue, "posted": row["posted"], "year": row["year"],
                          "_search": key(row["title"]+" "+row["category"]+" "+row["kind"]), "_owner": ownership})
    return len(rows), list(groups.values())


def browse(path, query="", kind="", category="", page=1, missing=False, owned=frozenset(), sort="newest", actionable=None, volume_owned=None, library_groups=None):
    path = Path(path)
    if not path.is_file():
        return {"available":False, "total":0, "matches":0, "items":[],"pages":1,"page":1,"listing_count":0}
    if kind and kind not in KINDS or category and category not in CATEGORIES or sort not in ("newest","oldest","title"):
        raise ValueError("Invalid catalog filter")
    page = max(1, int(page))
    total, groups = load_snapshot(str(path), path.stat().st_mtime_ns)
    query = str(query)[:160]
    explicit = re.search(r"#\s*(\d+(?:\.\d+)?)", query)
    tokens = [key(t) for t in re.sub(r"#\s*\d+(?:\.\d+)?", "", query).split() if key(t)]
    issue_filter = number(explicit[1]) if explicit else None
    result = []
    matched_listings = 0
    for g in groups:
        if actionable is not None and (not g["grouped"] or (g["category"],exact_title(g["title"]),g["year"]) not in actionable):continue
        if kind and g["kind"] != kind or category and g["category"] != category:
            continue
        matches = [r for r in g["rows"] if (not issue_filter or r["number"] == issue_filter) and all(t in r["_search"] for t in tokens)]
        if not matches:
            continue
        gkey=(g["category"],exact_title(g["title"]),g["year"])
        nums=(volume_owned or {}).get(gkey,frozenset())
        owned_count = sum((r["_owner"] is not None and r["_owner"] in owned) or r["number"] in nums for r in matches)
        if missing and (gkey in (library_groups or {}) or owned_count == len(matches)):
            continue
        matched_listings += len(matches)
        result.append((g,matches,owned_count))
    if sort == "oldest":
        result.sort(key=lambda x: (x[0]["posted"] or "", key(x[0]["title"])))
    elif sort == "title":
        result.sort(key=lambda x: (key(x[0]["title"]),x[0]["year"] or 0))
    count=len(result)
    pages=max(1,(count+PAGE_SIZE-1)//PAGE_SIZE)
    page=min(page,pages)
    items=[]
    for g, matches, owned_count in result[(page-1)*PAGE_SIZE:page*PAGE_SIZE]:
        issues=sorted({r["number"] for r in matches if r["number"]},key=float)
        gkey=(g["category"],exact_title(g["title"]),g["year"])
        volume=actionable.get(gkey) if isinstance(actionable,dict) else None
        local=(library_groups or {}).get(gkey)
        items.append({**{k:v for k,v in g.items() if k!="rows"},
                      "catalog_id":volume[0] if volume else None,
                      "in_library":gkey in (library_groups or {}),
                      "local":{"publisher":local[0],"series":local[1]} if local else None,
                      "listed_count":len(matches),"owned_count":owned_count,
                      "issues":issues[:100],"issue_count":len(issues),
                      "latest_issue":issues[-1] if issues else None,
                      "availability":"unverified",
                      "publisher":actionable.get((g["category"],exact_title(g["title"]),g["year"]),(None,None,None,None))[2] if isinstance(actionable,dict) else None})
    return {"available":True,"listing_count":total,"total":count,"matches":matched_listings,
            "items":items,"pages":pages,"page":page}



def exact_title(value):
    """Preserve punctuation and word boundaries: a title resemblance is not an identity."""
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).translate(str.maketrans({"–":"-","—":"-","‐":"-","‑":"-"})).casefold().split())


def publisher_category(publisher):
    return {"marvel":"Marvel","marvel comics":"Marvel","dc":"DC","dc comics":"DC"}.get(exact_title(publisher))


def local_identity(row, base):
    """Only explicit single issue filenames, including an explicit issue year."""
    category = publisher_category(row.get("publisher"))
    match = re.fullmatch(r"(.+?)\s+(?:Issue\s+|#\s*)(\d+(?:\.\d+)?)\s+\(((?:18|19|20)\d{2})\)", str(row.get("title") or ""), re.I)
    if not category or not match or exact_title(match[1]) != exact_title(base):
        return None
    return category, exact_title(base), number(match[2]), int(match[3])


@lru_cache(maxsize=1)
def exact_index(path, stamp):
    """Metadata-only index: deliberately excludes source URLs and archives."""
    result = defaultdict(int)
    with sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro&immutable=1", uri=True) as c:
        for title, category, issue, year in c.execute(
            "SELECT title,category,number,year FROM listing WHERE kind='Single issue' AND category IN ('Marvel','DC')"
        ):
            issue = number(issue)
            base = series_title(title, issue, year)
            if base:
                result[(category, exact_title(base), issue, year)] += 1
    return dict(result)


def compare_series(path, publisher, base, start_year, rows, coverage):
    """Compare actual library files and already-known dated gaps against the local index.

    Never infer missing issues, volume identity, ownership, completeness, or link
    availability from this snapshot. Missing comparisons require verified local
    coverage; unknown publishers, ranges, dates and ambiguous year matches stay
    unresolved. Same-issue files are candidates for review, not deletions.
    """
    path = Path(path)
    category = publisher_category(publisher)
    if not path.is_file() or not category or not base:
        return None
    try:
        index = exact_index(str(path), path.stat().st_mtime_ns)
    except (OSError, sqlite3.Error):
        return None
    by_issue = defaultdict(set)
    files = defaultdict(list)
    for row in rows:
        ident = local_identity(row, base)
        if ident and (not start_year or ident[3] >= int(start_year)):
            files[ident].append(row["id"])
            if ident in index:
                by_issue[ident[2]].add(ident[3])
    owned = [{"number": n, "year": next(iter(years))} for n,years in by_issue.items() if len(years)==1]
    duplicates = [{"number": ident[2], "year": ident[3], "files": len(ids)} for ident,ids in files.items() if len(ids)>1]
    missing = []
    # Only existing authoritative (or already cached) gaps are compared. A
    # source listing is not a series catalog and cannot supply new gap rows.
    if (start_year and coverage.get("state")=="matched" and str(coverage.get("year"))==str(start_year)
            and exact_title(coverage.get("volume"))==exact_title(base)):
        present_numbers = {ident[2] for ident in files}
        for issue in coverage.get("missing", []):
            n = number(issue.get("number"))
            years = {int(str(issue[k])[:4]) for k in ("date","store_date") if re.match(r"^(?:18|19|20)\d{2}-\d{2}-\d{2}$", str(issue.get(k) or ""))}
            matches = {y for y in years if y>=int(start_year) and (category, exact_title(base), n, y) in index}
            if n and n not in present_numbers and len(matches)==1:
                missing.append({"number":n,"year":next(iter(matches))})
    sort = lambda item: (float(item["number"]), item["year"])
    return {"owned":sorted(owned,key=sort), "missing":sorted(missing,key=sort),
            "duplicate_candidates":sorted(duplicates,key=sort),
            "source":"Local listing metadata", "availability":"unverified"}


def selected_issue(path, title, category, issue, year):
    """Revalidate the submitted identity against the immutable local snapshot."""
    path = Path(path)
    if not path.is_file() or category not in CATEGORIES or not isinstance(title, str) or not title.strip():
        raise ValueError("Catalog entry not found.")
    n = number(issue)
    if not n or type(year) is not int or not 1800 <= year <= 2099:
        raise ValueError("Choose a numbered issue from the catalog.")
    index = exact_index(str(path), path.stat().st_mtime_ns) if category in ("Marvel", "DC") else None
    if index is not None:
        if (category, exact_title(title), n, year) not in index:
            raise ValueError("Catalog entry not found.")
    else:
        _, groups = load_snapshot(str(path), path.stat().st_mtime_ns)
        if not any(g["grouped"] and g["category"] == category and g["year"] == year and exact_title(g["title"]) == exact_title(title)
                   and any(r["number"] == n for r in g["rows"]) for g in groups):
            raise ValueError("Catalog entry not found.")
    return n


def title_words(value):
    # Ignore typography between words, not differences in the words themselves.
    value=unicodedata.normalize("NFKC",str(value or "")).casefold().replace("’","'").replace("'","")
    return tuple(re.findall(r"[^\W_]+",value,re.UNICODE))


def group_numbers(path,title,category,year):
    path=Path(path)
    _,groups=load_snapshot(str(path),path.stat().st_mtime_ns)
    return {r["number"] for g in groups if g["grouped"] and g["category"]==category and g["year"]==year and exact_title(g["title"])==exact_title(title) for r in g["rows"] if r["number"]}
