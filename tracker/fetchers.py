"""Fetch jobs from public job-board endpoints (Workday, Greenhouse, SmartRecruiters,
TalentBrew, Workable, Recruitee) and normalise them.
Each fetcher returns a list of dicts: company,title,location,url,description,id."""
import html
import re
import requests
from urllib.parse import unquote

UA = {"User-Agent": "Mozilla/5.0 (personal job-search script; hyderabad-gcc-tracker)"}
TIMEOUT = 25


def clean(text):
    text = html.unescape(text or "")
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _get(url, **kw):
    r = requests.get(url, headers=UA, timeout=TIMEOUT, **kw)
    r.raise_for_status()
    return r.json()


def greenhouse(company, slug):
    data = _get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", params={"content": "true"})
    return [dict(company=company, id=f"gh-{slug}-{j['id']}", title=j.get("title", ""),
                 location=(j.get("location") or {}).get("name", ""), url=j.get("absolute_url", ""),
                 description=clean(j.get("content"))) for j in data.get("jobs", [])]


def workday(company, tenant, wd, site, queries, max_results_per_query=100):
    base = f"https://{tenant}.wd{wd}.myworkdayjobs.com"
    seen, out = set(), []
    page_size = 20

    def request_page(query, offset, applied_facets):
        r = requests.post(f"{base}/wday/cxs/{tenant}/{site}/jobs", headers=UA, timeout=TIMEOUT,
                          json={"appliedFacets": applied_facets, "limit": page_size,
                                "offset": offset, "searchText": query})
        r.raise_for_status()
        return r.json()

    for q in queries:
        first_page = request_page(q, 0, {})
        country = next((f for f in first_page.get("facets", []) if f.get("descriptor") == "Country"), None)
        india = next((v.get("id") for v in (country or {}).get("values", [])
                      if str(v.get("descriptor") or "").lower() == "india"), None)
        applied_facets = {country["facetParameter"]: [india]} if india and country.get("facetParameter") else {}
        if applied_facets:
            first_page = request_page(q, 0, applied_facets)
        for offset in range(0, max_results_per_query, page_size):
            page = first_page if offset == 0 else request_page(q, offset, applied_facets)
            postings = page.get("jobPostings", [])
            for j in postings:
                path = j.get("externalPath", "")
                if not path or path in seen:
                    continue
                seen.add(path)
                location = j.get("locationsText", "")
                if not location:
                    path_parts = path.strip("/").split("/")
                    if len(path_parts) > 1 and path_parts[0].lower() == "job":
                        location = re.sub(r"-+", ", ", unquote(path_parts[1])).strip(", ")
                out.append(dict(company=company, id=f"wd-{tenant}-{path}", title=j.get("title", ""),
                                location=location, url=f"{base}/{site}{path}", description=""))
            if len(postings) < page_size:
                break
    return out


def smartrecruiters(company, company_id, title_include, title_exclude):
    base = f"https://api.smartrecruiters.com/v1/companies/{company_id}/postings"
    out = []
    offset, limit = 0, 100
    while True:
        page = _get(base, params={"limit": limit, "offset": offset})
        postings = page.get("content", [])
        for posting in postings:
            title = posting.get("name", "")
            if not any(re.search(pattern, title, re.I) for pattern in title_include):
                continue
            if any(re.search(pattern, title, re.I) for pattern in title_exclude):
                continue
            details = _get(f"{base}/{posting['id']}")
            sections = (details.get("jobAd") or {}).get("sections") or {}
            description = clean(" ".join(
                clean((sections.get(section) or {}).get("text"))
                for section in ("jobDescription", "qualifications", "additionalInformation")
            ))
            location = details.get("location") or posting.get("location") or {}
            out.append(dict(company=company, id=f"sr-{company_id}-{posting['id']}", title=title,
                            location=location.get("fullLocation", ""),
                            url=details.get("postingUrl") or details.get("applyUrl", ""),
                            description=description))
        offset += len(postings)
        if not postings or offset >= page.get("totalFound", 0):
            break
    return out


WORKDAY_URL = re.compile(r"https://(([a-z0-9-]+)\.wd\d+\.myworkdayjobs\.com)/([^/?]+)(/job/[^?]+)", re.I)


def workday_details(url):
    """Return (location, description) for a Workday posting URL from workday()."""
    m = WORKDAY_URL.match(url or "")
    if not m:
        return None
    host, tenant, site, path = m.groups()
    info = _get(f"https://{host}/wday/cxs/{tenant}/{site}{path}").get("jobPostingInfo") or {}
    locations = [info.get("location") or ""] + list(info.get("additionalLocations") or [])
    return "; ".join(l for l in locations if l), clean(info.get("jobDescription"))


def talentbrew(company, base, org_id, queries, location, max_pages=5):
    """TalentBrew career sites (e.g. schwabjobs.com). The search ignores location, so callers filter."""
    headers = {**UA, "X-Requested-With": "XMLHttpRequest"}
    found = {}
    for q in queries:
        for page_no in range(1, max_pages + 1):
            r = requests.get(f"{base}/search-jobs/results", headers=headers, timeout=TIMEOUT, params={
                "ActiveFacetID": 0, "CurrentPage": page_no, "RecordsPerPage": 100, "Keywords": q,
                "Location": location, "SearchResultsModuleName": "Search Results",
                "SearchFiltersModuleName": "Search Filters", "SortCriteria": 0, "SortDirection": 0,
                "SearchType": 5, "OrganizationIds": org_id})
            r.raise_for_status()
            rows = re.findall(r'href="(/job/[^"]+)"[^>]*>\s*<h2>([^<]+)</h2>\s*<span class="job-location">([^<]+)',
                              r.json().get("results", ""))
            for path, title, loc in rows:
                found[path] = dict(company=company, id=f"tb-{org_id}-{path.rstrip('/').rsplit('/', 1)[-1]}",
                                   title=clean(title).strip("​ "), location=clean(loc),
                                   url=base + path, description="")
            if len(rows) < 100:
                break
    return list(found.values())


def talentbrew_description(url):
    r = requests.get(url, headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    m = re.search(r'class="ats-description"[^>]*>(.*?)</section>', r.text, re.S)
    return clean(m.group(1)) if m else ""


def workable(company, slug):
    data = _get(f"https://apply.workable.com/api/v1/widget/accounts/{slug}", params={"details": "true"})
    return [dict(company=company, id=f"wk-{slug}-{j.get('shortcode')}", title=j.get("title", ""),
                 location=", ".join(filter(None, [j.get("city"), j.get("state"), j.get("country"),
                                                  "Remote" if j.get("telecommuting") else ""])),
                 url=j.get("url") or j.get("application_url", ""), description=clean(j.get("description")))
            for j in data.get("jobs", [])]


def recruitee(company, slug):
    data = _get(f"https://{slug}.recruitee.com/api/offers/")
    return [dict(company=company, id=f"rc-{slug}-{o.get('id')}", title=o.get("title", ""),
                 location=" ".join(filter(None, [o.get("location"), "Remote" if o.get("remote") else ""])),
                 url=o.get("careers_url", ""), description=clean(o.get("description")))
            for o in data.get("offers", [])]
