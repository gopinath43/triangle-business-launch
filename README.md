# Main Street: open a business in the Triangle

**Track:** Main Street · Opening a business, staying compliant
**Built at:** Claude Community × Tavily Build Day, Durham, Dec 12 2026

Someone starting a food truck, home bakery or salon in Raleigh, Durham, Cary or Chapel Hill
has to piece together rules from the city, the county and several North Carolina agencies.
Each site covers only its own part, so people miss steps or pay the wrong fee.
Type what you're opening and where, and in about a minute you get one ordered checklist
with a source for every step, who to call first, free local help, and a look at the local market.

**Demo video (1:43):** [demo/demo.mp4](demo/demo.mp4)

## How it works

| Step | What it does |
|---|---|
| Tavily **Search** + **Extract** | Searches only official city, county and NC state domains, then extracts the passages about permits, fees and steps |
| Tavily **List** | Finds free help for that county: Small Business Center, SBTDC, SCORE, city programs |
| Tavily **Entity** | Profiles the local small-business office: contacts, address, services |
| Tavily **Research** | Short cited brief on the local market: demand, competitors, prices |
| Tavily **Monitor** | Fingerprints every official page, and on the next run flags which ones changed |
| **Claude** | Reasons over all of it: orders the steps, flags sources that disagree on a fee, separates official facts from third-party claims, and lists what is still unconfirmed |

Search/Extract, List, Entity and Research run in parallel. Claude runs through the
Anthropic API when `ANTHROPIC_API_KEY` is set, otherwise through the Claude Code CLI (`claude -p`).

## Run it

Needs Python 3.11+ and a Tavily key ([app.tavily.com](https://app.tavily.com)).

```bash
cp .env.example .env        # add TAVILY_API_KEY, and ANTHROPIC_API_KEY if you have one
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python server.py                       # open http://127.0.0.1:8000
.venv/bin/python launch.py "food truck" Durham   # or from the terminal
```

Each run saves `out/<business>-<town>.md` and a monitor baseline next to it.
Sample outputs are in [`examples/`](examples/).

| File | What it is |
|---|---|
| `launch.py` | The pipeline: five Tavily skills in parallel, then Claude; also a CLI |
| `server.py` | Small web server (standard library only), streams progress to the page |
| `index.html` | The page |

## Put it online (Render, free)

1. Sign in at [render.com](https://render.com) with GitHub.
2. **New → Blueprint**, pick this repo. Render reads `render.yaml`.
3. Paste `TAVILY_API_KEY` and `ANTHROPIC_API_KEY` when asked, then **Apply**.
4. In 2-3 minutes you get a public `https://…onrender.com` link.

Built for public use: repeat questions (same business + town) load from a 12-hour cache at no cost,
each visitor gets 6 new checklists an hour, at most 3 build at once, and `/healthz` is the health check.
The free plan sleeps when idle (first visit takes ~30 s to wake) and its disk resets on redeploy,
so cached checklists and monitor baselines start over.

## Limits

- Four towns so far (Raleigh, Durham, Cary, Chapel Hill); each new town is one line in `launch.py`.
- Some PDF or document-library pages can't be read and are skipped.
- It is a starting point, not legal advice: confirm fees and rules with each agency.

## What's next

Scheduled monitoring: email a business owner when a permit page or fee they depend on changes.

---

## Demo script (2 minutes)

**Who we are (10s)**
"We're [team], on the Main Street track. We built a launch checklist for people opening a small business in the Triangle."

**The problem (20s)**
"Say you want to run a food truck in Durham. The rules are split across the City, Durham County Health, the NC Department of Revenue and the Secretary of State. Each site only covers its piece, and they don't always agree. People find out they missed a permit after they've already bought the truck."

**Show it working (60s)**
Type "food truck", pick Durham, click Build my checklist.
"You can watch it work: Tavily searches only official government sites, reads those pages, finds free local help, profiles the county's small-business office, and runs a quick market brief, all at once."
Scroll the result.
"Here's the ordered checklist, with a source link on every step. It noticed that two City of Durham pages disagree on the home occupation fee, $26 vs $55, and tells you to confirm. Fees that only came from third-party sites are marked as unconfirmed. Then: who to call first, free help like the SBTDC at NC Central and SCORE, and the local market: about 300 mobile vendors in Raleigh-Durham, with demand driven by events and breweries."
Point at the monitor box.
"It also saved a fingerprint of every official page. Next time you check, it tells you exactly which pages changed."

**How it works (20s)**
"Tavily does the reading: search and extract on official domains, plus list, entity, research and monitor. Claude does the reasoning: putting steps in order, catching conflicts between sources, and being clear about what it couldn't confirm."

**What's next (10s)**
"With another day, we'd turn the monitor into alerts: an email when a fee or rule you depend on changes."
