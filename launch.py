"""Main Street · Opening a business in the Triangle.

Give a business type and a Triangle town; get a cited, ordered checklist of the
registrations, licenses and permits it needs, built only from official
city, county and North Carolina state pages.

    .venv/bin/python launch.py "food truck" Durham
    .venv/bin/python launch.py "home bakery" Raleigh

Flow: Tavily search (official domains only) -> Tavily extract (relevant chunks)
-> Claude writes the checklist -> printed and saved to out/.

Claude runs through the Anthropic API when ANTHROPIC_API_KEY is set,
otherwise through the signed-in Claude Code CLI (`claude -p`).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import threading
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dotenv import find_dotenv, load_dotenv
from rich.console import Console
from rich.markdown import Markdown
from tavily import TavilyClient

console = Console()

# Official domains per town: town government + its county.
TOWNS: dict[str, dict] = {
    "raleigh": {"name": "Raleigh", "county": "Wake", "domains": ["raleighnc.gov", "wake.gov"]},
    "durham": {"name": "Durham", "county": "Durham", "domains": ["durhamnc.gov", "dconc.gov"]},
    "cary": {"name": "Cary", "county": "Wake", "domains": ["carync.gov", "wake.gov"]},
    "chapel hill": {
        "name": "Chapel Hill",
        "county": "Orange",
        "domains": ["townofchapelhill.org", "orangecountync.gov"],
    },
}

# North Carolina state agencies most new businesses touch.
STATE_DOMAINS = [
    "sosnc.gov",  # Secretary of State: LLC / corporation / assumed name
    "ncdor.gov",  # Department of Revenue: sales & use tax, withholding
    "nc.gov",
    "ncdhhs.gov",  # health / food safety rules
    "des.nc.gov",  # unemployment insurance (employers)
    "ncabc.gov",  # alcohol permits
    "ncagr.gov",  # Agriculture: home food processing, scales, some licenses
]

MAX_SOURCES = 10
CHARS_PER_SOURCE = 5000

SYSTEM_PROMPT = """You help people open a small business in North Carolina's Triangle.
You get a business type, a town, and four kinds of material gathered from the live web:
<permit> official government pages, <office> the town's small-business office page,
<help> pages from free business-help organizations, and <market> a cited research brief.
Use ONLY that material. Never invent fees, form numbers, phone numbers or timelines.

Write Markdown with exactly these parts, no preamble:
1. One-line summary (bold), naming the 2-3 agencies that matter most.
2. "## Your launch checklist": ordered steps (legal setup and state tax first, then local
   zoning, then health/fire/inspections, then renewals). Per step: what to do, the agency,
   cost/timing only if a <permit> source states it, and the source URL in brackets.
   If two sources disagree (say, on a fee), say so plainly.
3. "## Who to call first": from <office>: office name, phone, email, address, hours if given,
   and two specific questions to ask them about this business. Source URL.
4. "## Free local help": a table | Organization | How they help | Link |, only organizations
   that appear in <help> or <office>, most relevant to this business and county first, max 5.
5. "## Local market snapshot": 3-5 bullets from <market>: demand, competition, prices,
   anything a newcomer should know. Keep its source URLs. Say if the brief is thin.
6. "## Not confirmed by these sources": what such a business usually needs that the
   material did not cover, so the person knows what to ask.
Plain language. Only steps that apply to this business type."""


def _print(kind: str, text: str) -> None:
    console.print(f"[cyan]→ {kind}[/] {text}")


def gather(tavily: TavilyClient, business: str, town: dict, log=_print) -> list[dict]:
    """Search official domains, then extract the passages relevant to this business."""
    local = town["domains"]
    searches = [
        (f"{business} permit license requirements {town['name']} NC", local),
        (f"{business} zoning home occupation {town['name']}", local),
        (f"{business} {town['county']} County environmental health permit", local + ["ncdhhs.gov", "ncagr.gov"]),
        # Not business-specific on purpose: every business registers with the state.
        ("how to register a new business North Carolina sales and use tax", ["ncdor.gov"]),
        (f"{business} North Carolina state license requirements", STATE_DOMAINS),
    ]

    per_search: list[list[str]] = []
    for query, domains in searches:
        log("search", f"{query}  ·  {', '.join(domains)}")
        res = tavily.search(
            query,
            search_depth="advanced",
            max_results=3,
            include_domains=domains,
        )
        per_search.append([r["url"] for r in res.get("results", [])])

    # Take results round-robin so every search (city, county, state) is represented,
    # and drop duplicates that differ only by http/https, www, or a trailing slash.
    urls: list[str] = []
    seen: set[str] = set()
    for rank in range(max((len(r) for r in per_search), default=0)):
        for results in per_search:
            if rank >= len(results):
                continue
            url = results[rank]
            key = re.sub(r"^https?://(www\.)?", "", url.lower()).rstrip("/")
            if key in seen or key.endswith(".pdf"):
                continue
            seen.add(key)
            urls.append(url)
    urls = urls[:MAX_SOURCES]
    if not urls:
        return []

    log("extract", f"reading {len(urls)} official pages")
    ext = tavily.extract(
        urls,
        query=f"requirements, permits, licenses, fees and steps to open a {business}",
        chunks_per_source=4,
        extract_depth="advanced",
    )
    sources = [
        {"url": r["url"], "content": (r.get("raw_content") or "")[:CHARS_PER_SOURCE]}
        for r in ext.get("results", [])
        if r.get("raw_content")
    ]
    for f in ext.get("failed_results", []):
        log("skip", f"could not read {f.get('url')}")
    return sources


def ask_claude(prompt: str) -> tuple[str, str]:
    """Return (answer, backend used)."""
    if os.getenv("ANTHROPIC_API_KEY"):
        from anthropic import Anthropic

        model = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")
        resp = Anthropic().messages.create(
            model=model,
            max_tokens=12000,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt}],
        )
        text = "".join(b.text for b in resp.content if b.type == "text")
        if resp.stop_reason == "max_tokens":
            text += "\n\n_(The checklist was cut short. Run it again or check the sources below.)_"
        return text.strip(), f"Anthropic API · {model}"

    if not shutil.which("claude"):
        raise RuntimeError("Set ANTHROPIC_API_KEY in .env, or install and sign in to Claude Code.")
    cmd = [
        "claude", "-p",
        "--tools", "",  # reasoning only: no file, shell or web tools
        "--no-session-persistence",
        "--system-prompt", SYSTEM_PROMPT,
        "--output-format", "text",
        "--model", os.getenv("CLAUDE_CLI_MODEL", "sonnet"),
    ]
    out = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=600)
    if out.returncode != 0:
        raise RuntimeError(f"claude -p failed: {out.stderr.strip() or out.stdout.strip()}")
    return out.stdout.strip(), "Claude Code (claude -p)"


def local_help(tavily: TavilyClient, business: str, town: dict, log=_print) -> list[dict]:
    """Tavily List: free startup-help organizations serving this county."""
    queries = [
        (f"free small business counseling {town['county']} County North Carolina",
         ["sbtdc.org", "score.org", "ncsbc.net", "nccommunitycolleges.edu"]),
        (f"small business center startup help {town['name']}", town["domains"]),
    ]
    seen, items = set(), []
    for query, domains in queries:
        log("list", f"{query}  ·  {', '.join(domains)}")
        res = tavily.search(query, search_depth="advanced", max_results=5, include_domains=domains)
        for r in res.get("results", []):
            if r["url"] not in seen:
                seen.add(r["url"])
                items.append({"url": r["url"], "content": f"{r.get('title', '')}\n{r.get('content', '')}"})
    return items[:8]


def first_call(tavily: TavilyClient, town: dict, log=_print) -> dict | None:
    """Tavily Entity: profile the town's small-business office (contacts, services)."""
    query = f"{town['name']} small business economic development office contact"
    log("entity", f"{query}  ·  {', '.join(town['domains'])}")
    res = tavily.search(query, search_depth="advanced", max_results=2, include_domains=town["domains"])
    if not res.get("results"):
        return None
    url = res["results"][0]["url"]
    ext = tavily.extract([url], query="office name, phone, email, address, hours, services for new businesses",
                         chunks_per_source=4)
    rows = ext.get("results", [])
    return {"url": url, "content": (rows[0].get("raw_content") or "")[:CHARS_PER_SOURCE]} if rows else None


def market_research(tavily: TavilyClient, business: str, town: dict, log=_print, limit_s: int = 180) -> dict | None:
    """Tavily Research: short cited brief on the local market."""
    log("research", f"local market for a {business} in {town['name']} (Tavily Research, mini)")
    task = tavily.research(
        input=(f"Local market for a new {business} in {town['name']}, North Carolina "
               f"({town['county']} County): local demand, how many and what kind of competitors exist, "
               "typical prices, recent openings or closures. Brief, with sources."),
        model="mini",
    )
    started = time.time()
    while time.time() - started < limit_s:
        r = tavily.get_research(task["request_id"])
        if r.get("status") == "completed":
            urls = [x.get("url") for x in r.get("sources", []) if x.get("url")]
            return {"content": str(r.get("content", ""))[:8000], "sources": urls}
        if r.get("status") == "failed":
            break
        time.sleep(5)
    log("skip", "market research took too long, leaving it out")
    return None


def monitor(sources: list[dict], slug: str, out_dir: Path, log=_print) -> dict:
    """Tavily Monitor: fingerprint each official page and compare with the last check."""
    path = out_dir / f"{slug}.baseline.json"
    before = json.loads(path.read_text()) if path.exists() else {}
    now = time.strftime("%Y-%m-%d %H:%M")
    after, changed, new = {}, [], []
    for s in sources:
        digest = hashlib.sha256(s["content"].encode()).hexdigest()[:16]
        after[s["url"]] = {"hash": digest, "checked": now}
        if s["url"] not in before:
            new.append(s["url"])
        elif before[s["url"]]["hash"] != digest:
            changed.append(s["url"])
    path.write_text(json.dumps(after, indent=1))
    result = {
        "first_run": not before,
        "last_checked": max((v["checked"] for v in before.values()), default=None),
        "changed": changed,
        "new": [] if not before else new,
        "unchanged": len(sources) - len(changed) - (len(new) if before else len(sources)),
        "watched": len(sources),
    }
    if result["first_run"]:
        log("monitor", f"baseline saved for {len(sources)} official pages; re-run to see changes")
    else:
        log("monitor", f"{len(changed)} changed, {len(result['new'])} new, {result['unchanged']} unchanged since {result['last_checked']}")
    return result


def build_prompt(business, town, sources, office=None, help_items=(), market=None) -> str:
    parts = [f"Business: {business}\nTown: {town['name']}, {town['county']} County, North Carolina\n"
             f"Today: {time.strftime('%Y-%m-%d')}"]
    parts += [f'<permit url="{s["url"]}">\n{s["content"]}\n</permit>' for s in sources]
    if office:
        parts.append(f'<office url="{office["url"]}">\n{office["content"]}\n</office>')
    parts += [f'<help url="{h["url"]}">\n{h["content"]}\n</help>' for h in help_items]
    if market:
        parts.append(f"<market sources=\"{' '.join(market['sources'][:8])}\">\n{market['content']}\n</market>")
    return "\n\n".join(parts)


# ---------- link hygiene: every link shown to a user must point at a real, live page ----------
BROWSER_UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                            "(KHTML, like Gecko) Chrome/130 Safari/537.36"}
URL_RE = r"https?://[^\s\)\]\>\"'|]+"


def clean_url(url: str) -> str:
    return url.replace("&amp%3B", "&").replace("%26amp%3B", "&").replace("&amp;", "&").rstrip(".,;:")


def url_alive(url: str) -> bool:
    """False only for links that are clearly broken. Government sites often answer 403 to
    scripts but open fine in a browser, so 401/403/429 count as alive."""
    import httpx
    from urllib.parse import urlparse

    host = urlparse(url).netloc
    if not host or "@" in host or "." not in host:
        return False
    try:
        with httpx.Client(follow_redirects=True, timeout=8, headers=BROWSER_UA) as c:
            r = c.head(url)
            if r.status_code >= 400 and r.status_code not in (401, 403, 429):
                r = c.get(url)
    except httpx.HTTPError:
        return False
    return r.status_code < 400 or r.status_code in (401, 403, 429)


def live_urls(urls: list[str]) -> list[str]:
    cleaned = list(dict.fromkeys(clean_url(u) for u in urls))
    with ThreadPoolExecutor(max_workers=16) as pool:
        alive = list(pool.map(url_alive, cleaned))
    return [u for u, ok in zip(cleaned, alive) if ok]


def fix_links(markdown: str, allowed: list[str]) -> str:
    """Keep only links to checked sources, repair URLs Claude cut short, show short labels."""
    from urllib.parse import urlparse

    def resolve(url: str) -> str | None:
        url = clean_url(url)
        if url in allowed:
            return url
        if len(url) > 15:
            longer = [a for a in allowed if a.startswith(url)]
            if longer:
                return longer[0]
        return None

    def label(url: str) -> str:
        return f"[{urlparse(url).netloc.removeprefix('www.')} ↗]({url})"

    def md_link(m):  # [text](url)
        url = resolve(m.group(2))
        return f"[{m.group(1)}]({url})" if url else m.group(1)

    def bracketed(m):  # [url]
        url = resolve(m.group(1))
        return label(url) if url else ""

    def bare(m):  # url
        url = resolve(m.group(0))
        return label(url) if url else ""

    markdown = re.sub(r"\[([^\]\n]+)\]\((" + URL_RE + r")\)", md_link, markdown)
    markdown = re.sub(r"\[(" + URL_RE + r")\](?!\()", bracketed, markdown)
    markdown = re.sub(r"\[(" + URL_RE + r")(?![\]\w/])", bracketed, markdown)  # unclosed [url
    markdown = re.sub(r"(?<![\(\[])" + URL_RE, bare, markdown)
    return re.sub(r"[ \t]+\n", "\n", markdown)


def run(business: str, town: dict, log=_print) -> dict:
    """Search+Extract, List, Entity and Research in parallel -> Monitor -> Claude -> Markdown."""
    tavily = TavilyClient()
    lock = threading.Lock()

    def safe_log(kind, text):
        with lock:
            log(kind, text)

    def soft(fn, *a):  # a side skill failing should not sink the checklist
        try:
            return fn(*a, safe_log)
        except Exception as exc:
            safe_log("skip", f"{fn.__name__} failed: {exc}")
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        f_sources = pool.submit(gather, tavily, business, town, safe_log)
        f_help = pool.submit(soft, local_help, tavily, business, town)
        f_office = pool.submit(soft, first_call, tavily, town)
        f_market = pool.submit(soft, market_research, tavily, business, town)
        sources = f_sources.result()
        if not sources:
            raise RuntimeError("No official pages found. Try a more common business type.")
        help_items, office, market = f_help.result() or [], f_office.result(), f_market.result()

    slug = re.sub(r"[^a-z0-9]+", "-", f"{business}-{town['name']}".lower()).strip("-")
    out_dir = Path(__file__).parent / "out"
    out_dir.mkdir(exist_ok=True)
    watch = monitor(sources, slug, out_dir, safe_log)

    log("claude", f"reasoning over {len(sources)} official pages, {len(help_items)} help listings"
                  f"{', the office profile' if office else ''}{' and the market brief' if market else ''}")
    answer, backend = ask_claude(build_prompt(business, town, sources, office, help_items, market))

    log("check", "checking every cited link")
    cited = [s["url"] for s in sources] + ([office["url"]] if office else []) \
        + [h["url"] for h in help_items] + (market["sources"] if market else [])
    all_urls = live_urls(cited)
    answer = fix_links(answer, all_urls)

    skills = ["Search", "Extract", "Monitor"] + (["List"] if help_items else []) \
        + (["Entity"] if office else []) + (["Research"] if market else [])
    header = f"# Opening a {business} in {town['name']}, NC\n\n"
    footer = "\n\n---\nSources read:\n" + "\n".join(f"- {u}" for u in dict.fromkeys(all_urls))
    footer += (f"\n\n_Generated {time.strftime('%Y-%m-%d')} with Tavily ({', '.join(skills)}) + {backend}. "
               "Verify with each agency before applying._\n")
    (out_dir / f"{slug}.md").write_text(header + answer + footer)
    return {
        "title": header.strip("# \n"),
        "markdown": answer,
        "sources": list(dict.fromkeys(all_urls)),
        "backend": backend,
        "skills": skills,
        "monitor": watch,
        "file": str(out_dir / f"{slug}.md"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Cited launch checklist for a Triangle business.")
    parser.add_argument("business", help='e.g. "food truck", "home bakery", "hair salon"')
    parser.add_argument("town", help=f"one of: {', '.join(t['name'] for t in TOWNS.values())}")
    args = parser.parse_args()

    town = TOWNS.get(args.town.strip().lower())
    if not town:
        sys.exit(f"Unknown town {args.town!r}. Choose: {', '.join(t['name'] for t in TOWNS.values())}")

    load_dotenv(find_dotenv())
    if not os.getenv("TAVILY_API_KEY"):
        sys.exit("TAVILY_API_KEY is missing from .env")

    started = time.time()
    console.print(f"[bold]Opening a {args.business} in {town['name']}[/]\n")
    try:
        result = run(args.business, town)
    except RuntimeError as exc:
        sys.exit(str(exc))
    console.print()
    console.print(Markdown(f"# {result['title']}\n\n{result['markdown']}"))
    console.print(f"\n[green]Saved[/] {result['file']}  [dim]({time.time() - started:.0f}s · {result['backend']})[/]")

if __name__ == "__main__":
    main()
