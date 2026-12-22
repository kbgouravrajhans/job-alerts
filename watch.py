#!/usr/bin/env python3
"""Job alerts: finds fresh early-career openings in India and sends them to Telegram.

Sources: LinkedIn's public, logged-out job search and companies' own job boards.
No login, no paid service, Python standard library only.

  python3 watch.py --state state.json          normal run
  python3 watch.py --state state.json --dry    print alerts, send nothing, save nothing

Settings come from environment variables (GitHub secrets):
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID   where alerts go
  RESUME_LINKS      optional JSON {"analyst": url, "supply": url, ...}, keys as in KINDS
  MUTE_COMPANIES    optional, comma separated
"""
import argparse, concurrent.futures as cf, datetime as dt, html, json, os, re, time
import urllib.error, urllib.parse, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
UTC = dt.timezone.utc
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

SKIP_FROM_YEARS = 3       # jobs whose lowest experience asked is this or more are skipped
DETAILS_PER_RUN = 2       # LinkedIn job pages opened per run
PAUSE_MIN = 10            # wait after LinkedIn says "too many requests"
WAIT_DETAILS_MIN = 25     # alert without details once a job has waited this long
KEEP_DAYS = 45

KINDS = {
    "category": ("Category manager",
        r"category (associate|manager|executive|analyst|operations|specialist|management|growth)|assortment"
        r"|(?<!visual )merchandis(er|ing)\b|(assistant|associate) buyer|buying (associate|executive|manager)"
        r"|city (operations|manager|launcher)|marketplace (manager|associate|operations|executive|analyst)"
        r"|general manager\W+business\b(?! dev)"),
    "product": ("Associate product manager",
        r"(associate|assistant) product manager|\bapm\b|product (operations|ops)\b|product associate"),
    "deploy": ("Forward deployed / AI",
        r"forward[- ]deploy|deployment (strategist|engineer|associate|specialist)|\bfde\b"
        r"|\bai (analyst|associate|operations|solutions|automation|strategist)"
        r"|solutions? (associate|analyst)|implementation (associate|analyst|specialist)"),
    "supply": ("Supply chain / operations",
        r"supply (chain|plan)|demand plan|(material|production|inventory|capacity) (plan|control|analyst|specialist)"
        r"|inventory|logistics|fulfil+ment|procurement|control tower|\bs&op\b"
        r"|operations? (analyst|associate|executive|manager|specialist)|process (improvement|excellence)"),
    "office": ("Founder's office / program",
        r"founder.{0,2}s? office|chief of staff|program(me)? (management )?(associate|manager|analyst|coordinator)"
        r"|business operations|bizops|strategy (&|and) operations"),
    "analyst": ("Business / data analyst",
        r"(business|data|product|strategy|growth|insights?|reporting|bi|mis|decision|research|operations research) analyst"
        r"|business intelligence|decision analytics|business execution"
        r"|analyst.{0,25}(analytics|business|data|strategy|insights)|(associate|assoc\.?) analyst"),
}
QUERIES = [
    '"business analyst" OR "data analyst" OR "product analyst" OR "strategy analyst"',
    '"supply chain" OR "operations analyst" OR "demand planner" OR "supply planning"',
    '"forward deployed" OR "deployment strategist" OR "AI analyst" OR "AI associate"',
    '"founder\'s office" OR "program associate" OR "business operations" OR "program manager" OR "associate product manager"',
    '"category manager" OR "category associate" OR "category executive" OR "category operations" OR "city operations"',
]
BLOCK = re.compile(
    r"\b(senior|sr\.?|lead|head|director|vp|avp|vice president|president|principal|staff|architect"
    r"|general manager|intern|internship|trainee program|l[3-6]|iii|iv|sap|oracle|salesforce|servicenow"
    r"|actimize|aml|kyc|tax|audit|legal|hr|human resources?|sales|recruit\w*|talent|clinical"
    r"|general ledger|telecall\w*|security|warehouse worker|driver)\b", re.I)
INDIA = re.compile(r"india|bengaluru|bangalore|mumbai|delhi|gurgaon|gurugram|noida|hyderabad|pune|chennai"
                   r"|kolkata|ahmedabad|jaipur|indore|haryana|karnataka|maharashtra|telangana|tamil nadu", re.I)


def classify(title):
    # Companies such as Urban Company use these titles for early-career jobs; the years check still applies.
    if BLOCK.search(re.sub(r"\b(senior|sr\.?)\s+(?=category)|general manager(?=\W+business\b(?! dev))", "", title, flags=re.I)):
        return None
    for key, (_, pattern) in KINDS.items():
        if re.search(pattern, title, re.I):
            return key
    return None


# Years that describe the company or its people, not what the job asks for.
BOAST = re.compile(r"\b(founders?|founded|our team|we have|we've|we bring|leadership team|combined|collective|track record|history)\b", re.I)


def years_asked(text, title=""):
    """Experience ranges asked for in a posting, e.g. [(1, 2)]. Counts numbers near the word experience,
    after "minimum" or "at least", or written like "2-4 years in/at/as ..."."""
    text = f"Experience: {title}. {' ' * 90}{text}" if title else text
    found = []
    for m in re.finditer(r"(?<![\d.])(\d{1,2})(?:\.\d)?\s*(?:\+|(?:-|–|—|to)\s*(\d{1,2})(?:\.\d)?)?\s*\+?\s*(?:years?|yrs?)\b", text, re.I):
        low, high = int(m[1]), int(m[2]) if m[2] else None
        before, after = text[max(0, m.start() - 90):m.start()], text[m.end():m.end() + 90]
        if low > 15 or BOAST.search(before[-50:]) or re.match(r"['\u2019]?\s*(old|ago)\b", after, re.I):
            continue
        if (re.search(r"experience|\bexp\b", before + " " + after, re.I) or re.search(r"(minimum|at least)( of)?\s*$", before, re.I)
                or ("+" in m[0] or high) and re.match(r"['\u2019]?\s*(in|at|as|of|with)\b", after, re.I)):
            if (low, high) not in found:
                found.append((low, high))
    return found


def too_senior(ranges):
    """True for "3+", "3 to 5" and up. "2 to 5 years" starts at 2, so it stays. The highest figure in the post counts."""
    return bool(ranges) and max(r[0] for r in ranges) >= SKIP_FROM_YEARS


def fit_label(ranges):
    """Good fit when the job starts at 0 or 1 year, Stretch when it starts at 2. Nothing when the post gives no years."""
    if not ranges:
        return ""
    return "\u2705 Good fit" if max(r[0] for r in ranges) < 2 else "\U0001f7e0 Stretch"


def years_label(ranges):
    if not ranges:
        return "not found, check the post"
    return ", ".join(f"{a} to {b} years" if b else f"{a}+ years" for a, b in ranges[:3])


def experience(j):
    return "couldn't check, open the post" if j.get("unchecked") else years_label(j.get("years"))


def place(j):
    loc = (j.get("loc") or "").strip()
    return "India (city not given)" if loc.lower() == "india" else loc[:80] or "not given"


def applicants(text):
    m = re.search(r"(Be among the first|Over)?\s*([\d,]+) (?:applicants|people clicked apply)", text, re.I)
    if not m:
        return None, "not shown"
    n = int(m[2].replace(",", ""))
    first = (m[1] or "").lower()
    if first.startswith("be"):
        return 0, f"fewer than {n}"
    if first == "over":
        return n + 1, f"over {n}"
    return n, str(n)


def applicant_group(j):
    """Applicant count as a group. LinkedIn's public page says only 'first 25' below 25 and 'over 200' above 200."""
    if j["src"] != "LinkedIn":
        return "\u26aa Applicants: company site, not shown"
    n = j.get("applicants_n")
    if n is None:
        return "\u26aa Applicants: not shown, check the post"
    if n < 25:
        return "\U0001f7e2 Under 25 applicants"
    exact = f" ({n})" if n <= 200 else ""
    for top, icon in ((50, "\U0001f7e2"), (100, "\U0001f7e1"), (200, "\U0001f7e0")):
        if n <= top:
            return f"{icon} {top // 2} to {top} applicants{exact}"
    if n > 500:
        return "\U0001f6a8 Over 500 applicants"
    return "\U0001f534 Over 200 applicants, could be 500+ (LinkedIn hides the exact number)"


def posted_label(j):
    """Day the job was posted, e.g. 'Tue 22 Dec 2026 (3 minutes ago)'."""
    day = j.get("posted") or ""
    try:
        d = dt.datetime.fromisoformat(day.replace("Z", "+00:00"))
        day = (d.astimezone(IST) if d.tzinfo else d).strftime("%a %d %b %Y")
    except ValueError:
        day = day[:10]
    age = j.get("age") or ""
    return f"{day} ({age})" if day and age else day or age or "not shown"


def plain(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(html.unescape(s or "")))).strip()


def fetch(url, data=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", "ignore")


def parse_cards(page):
    out = []
    for li in re.findall(r"<li>(.*?)</li>", page, re.S):
        def g(p):
            m = re.search(p, li, re.S)
            return plain(m[1]) if m else ""
        jid = g(r"jobPosting:(\d+)")
        if jid:
            out.append(dict(id="li:" + jid, title=g(r'base-search-card__title">(.*?)</'),
                            company=g(r'base-search-card__subtitle">(.*?)</h4>') or "(hidden)",
                            loc=g(r'job-search-card__location">(.*?)</'), age=g(r"<time[^>]*>(.*?)</time>"),
                            posted=g(r'datetime="(.*?)"'), src="LinkedIn",
                            url=f"https://www.linkedin.com/jobs/view/{jid}"))
    return out


def linkedin_search(query):
    return parse_cards(fetch("https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?"
        + urllib.parse.urlencode({"keywords": query, "location": "India", "f_TPR": "r86400",
                                  "f_E": "2,3,4" if "category" in query else "2,3", "sortBy": "DD", "start": 0})))


def linkedin_details(job):
    text = plain(fetch("https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/" + job["id"][3:]))
    job["applicants_n"], job["applicants"] = applicants(text)
    job["years"] = years_asked(text, job["title"])


def company_board(src):
    kind, slug, out = src["ats"], src["slug"], []
    try:
        if kind == "greenhouse":
            for j in json.loads(fetch(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"))["jobs"]:
                out.append(dict(id=f"gh:{slug}:{j['id']}", title=j["title"], loc=(j.get("location") or {}).get("name") or "",
                                url=j["absolute_url"], posted=j.get("first_published") or j.get("updated_at") or "",
                                detail=f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{j['id']}"))
        elif kind == "lever":
            for j in json.loads(fetch(f"https://api.lever.co/v0/postings/{slug}?mode=json")):
                c = j.get("categories") or {}
                ts = j.get("createdAt")
                body = " ".join([j.get("descriptionPlain") or "", j.get("additionalPlain") or ""]
                                + [plain(x.get("content")) for x in j.get("lists") or []])
                out.append(dict(id=f"lv:{slug}:{j['id']}", title=j["text"],
                                loc=", ".join(dict.fromkeys([c.get("location") or ""] + (c.get("allLocations") or []))),
                                url=j["hostedUrl"], text=body,
                                posted=dt.datetime.fromtimestamp(ts / 1000, UTC).isoformat() if ts else ""))
        elif kind == "ashby":
            for j in json.loads(fetch(f"https://api.ashbyhq.com/posting-api/job-board/{slug}"))["jobs"]:
                if j.get("isListed", True):
                    locs = [j.get("location") or ""] + [x.get("location") or "" for x in j.get("secondaryLocations") or []]
                    out.append(dict(id=f"as:{slug}:{j['id']}", title=j["title"], loc=", ".join(locs), url=j["jobUrl"],
                                    posted=j.get("publishedAt") or "", text=j.get("descriptionPlain") or ""))
    except Exception as e:
        return src["name"], [], type(e).__name__
    for j in out:
        j.update(company=src["name"], src="Company site")
    return src["name"], out, None


def new_state():
    return {"seen": {}, "pending": [], "outbox": [], "runs": 0, "boards": [], "pause_until": "",
            "day": {"date": "", "runs": 0, "li_ok": 0, "sent": 0}}


def check(state, companies, muted=(), now=None, sleep=time.sleep,
          search=linkedin_search, details=linkedin_details, board=company_board):
    """One round. Updates state; returns (alerts, info)."""
    now = now or dt.datetime.now(UTC)
    stamp = now.isoformat()
    state["runs"] += 1
    info = {"linkedin": "ok", "listed": 0, "board_errors": 0, "open_boards": [], "ok_boards": [], "skipped": []}
    alerts = []

    def wanted(j):
        j["kind"] = classify(j["title"])
        return bool(j["kind"] and INDIA.search(j["loc"])
                    and not any(m and m in j["company"].lower() for m in muted))

    # Company boards. The first time a board answers, its existing jobs are only remembered.
    with cf.ThreadPoolExecutor(8) as ex:
        for name, jobs, err in ex.map(board, companies):
            if err:
                info["board_errors"] += 1
                continue
            info["ok_boards"].append(name)
            known = name in state["boards"]
            for j in jobs:
                if not wanted(j):
                    continue
                info["open_boards"].append(j)
                if j["id"] in state["seen"]:
                    continue
                if known:
                    text = j.get("text") or ""
                    if j.get("detail"):
                        try:
                            text = plain(json.loads(fetch(j["detail"])).get("content"))
                        except Exception:
                            j["unchecked"] = True
                    j["years"], j["applicants"] = years_asked(text, j["title"]), "not shown on company sites"
                    alerts.append(j)
                state["seen"][j["id"]] = stamp
            if not known:
                state["boards"].append(name)

    # LinkedIn: one search per run (the searches take turns), then a few job pages.
    if state["pause_until"] > stamp:
        info["linkedin"] = "paused"
    else:
        try:
            found = search(QUERIES[state["runs"] % len(QUERIES)])
            info["listed"] = len(found)
            for j in found:
                if j["id"] not in state["seen"]:
                    state["seen"][j["id"]] = stamp
                    if wanted(j):
                        state["pending"].append(dict(j, found=stamp))
            for _ in range(DETAILS_PER_RUN):
                if not state["pending"]:
                    break
                sleep(4)
                j = state["pending"][-1]           # newest first
                details(j)
                state["pending"].pop()
                alerts.append(j)
        except urllib.error.HTTPError as e:
            info["linkedin"] = f"error {e.code}"
            if e.code in (429, 403, 999):
                info["linkedin"] = "blocked"
                state["pause_until"] = (now + dt.timedelta(minutes=PAUSE_MIN)).isoformat()
        except Exception as e:
            info["linkedin"] = type(e).__name__
    cutoff = (now - dt.timedelta(minutes=WAIT_DETAILS_MIN)).isoformat()
    for j in [p for p in state["pending"] if p["found"] < cutoff]:
        state["pending"].remove(j)
        j["years"], j["unchecked"] = years_asked("", j["title"]), True
        j["applicants"] = "couldn't check"
        alerts.append(j)

    old = (now - dt.timedelta(days=KEEP_DAYS)).isoformat()
    open_ids = {j["id"] for j in info["open_boards"]}
    state["seen"] = {k: (stamp if k in open_ids else v) for k, v in state["seen"].items() if v > old or k in open_ids}
    info["skipped"] = [j for j in alerts if too_senior(j["years"])]
    alerts = [j for j in alerts if not too_senior(j["years"])]
    for j in alerts:
        j.pop("text", None)
        j.pop("detail", None)
    return alerts, info


def message(j):
    e = lambda s: html.escape(str(s), quote=False)
    where = "LinkedIn" if j["src"] == "LinkedIn" else "Company's own site"
    fit = fit_label(j.get("years"))
    return (f"<b>{e(j['title'])}</b>\n{e(j['company'])}\n\U0001f4cd Location: {e(place(j))}\n\n{e(applicant_group(j))}\n"
            f"Posted: {e(posted_label(j))}\nExperience: {e(experience(j))}{e(" (" + fit + ")") if fit else ""}\n"
            f"Found on: {where}\nResume to use: {e(KINDS[j['kind']][0])}")


def telegram(token, chat, text, buttons=None):
    body = {"chat_id": chat, "text": text, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}}
    if buttons:
        body["reply_markup"] = {"inline_keyboard": [r for r in (buttons[:1], buttons[1:]) if r]}
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status == 200
        except Exception as e:                   # never print the address: it contains the key
            print("Telegram did not accept a message:", type(e).__name__, getattr(e, "code", ""))
            if isinstance(e, urllib.error.HTTPError) or attempt == 2:
                return False                     # stays queued for the next run
            time.sleep(4)


def buttons_for(j, links):
    b = [{"text": "Open job", "url": j["url"]}]
    tap = "apply:" + j["id"]                     # answered by the owner's own computer, not by this script
    if len(tap.encode()) <= 64:
        b.insert(0, {"text": "Apply", "callback_data": tap})
    if links.get(j["kind"]):
        b.append({"text": "Get resume", "url": links[j["kind"]]})
    return b


def send_all(state, alerts, token, chat, links, send=telegram, sleep=time.sleep):
    """Sends queued and new alerts. Anything Telegram refuses stays queued for the next run."""
    queue, state["outbox"], sent = state["outbox"] + alerts, [], 0
    for i, j in enumerate(queue):
        if send(token, chat, message(j), buttons_for(j, links)):
            sent += 1
            sleep(1)
        else:
            state["outbox"] = queue[i:][-40:]
            break
    return sent


def daily_note(state, now, ok, sent):
    """Once a day after 9 am India time: a short 'still working' note. Returns text or None."""
    d, today = state["day"], now.astimezone(IST)
    note = None
    if d["date"] != today.date().isoformat() and today.hour >= 9:
        if d["date"]:
            note = (f"Job alerts are running. Since the last note: {d['runs']} checks, "
                    f"LinkedIn answered {d['li_ok']} of them, {d['sent']} alerts sent.")
        state["day"] = d = {"date": today.date().isoformat(), "runs": 0, "li_ok": 0, "sent": 0}
    d["runs"] += 1
    d["li_ok"] += ok
    d["sent"] += sent
    return note


def load_state(path):
    state = new_state()
    if path.exists():
        state.update(json.loads(path.read_text()))
    return state


def save_state(path, state):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", type=Path, default=HERE / "state.json")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    env = os.environ.get
    token, chat = env("TELEGRAM_BOT_TOKEN", ""), env("TELEGRAM_CHAT_ID", "")
    links = json.loads(env("RESUME_LINKS") or "{}")
    muted = [m.strip().lower() for m in env("MUTE_COMPANIES", "").split(",") if m.strip()]
    state = load_state(a.state)
    now = dt.datetime.now(UTC)
    alerts, info = check(state, json.loads((HERE / "companies.json").read_text()), muted, now)
    print(f"LinkedIn: {info['linkedin']}, {info['listed']} listed. Company boards: {len(info['ok_boards'])} ok, "
          f"{info['board_errors']} failed. Alerts: {len(alerts)}. "
          f"Skipped for {SKIP_FROM_YEARS}+ years: {len(info['skipped'])}. Waiting: {len(state['pending'])}")
    if a.dry:
        for j in alerts:
            print("\n" + message(j) + "\n" + j["url"])
        return
    if token and chat:
        if env("SEND_TEST") == "true":
            print("Test message sent:", telegram(token, chat, "Test from GitHub: the cloud checker can reach you."))
        sent = send_all(state, alerts, token, chat, links)
        print(f"Telegram alerts sent: {sent}. Queued: {len(state['outbox'])}")
        note = daily_note(state, now, info["linkedin"] == "ok", sent)
        if note:
            telegram(token, chat, note)
    else:
        print("Telegram is not set up yet, so nothing was sent.")
    save_state(a.state, state)


if __name__ == "__main__":
    main()
