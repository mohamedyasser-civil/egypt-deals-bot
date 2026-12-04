#!/usr/bin/env python3
"""Egypt deals bot: Jumia Egypt collector + Amazon.eg via the public AzDealsEG channel preview -> real-discount filter -> Telegram.
Config via env: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, CONTACT_EMAIL,
MIN_DISCOUNT (default 60), MIN_HISTORY_DAYS (default 7), SEND_UNVERIFIED (0/1), MAX_PAGES, DRY_RUN."""
import os, re, json, time, html, sys, statistics, urllib.request, urllib.parse, urllib.robotparser
from datetime import date, timedelta

MIN_DISC = float(os.getenv("MIN_DISCOUNT", "60"))
MIN_DAYS = int(os.getenv("MIN_HISTORY_DAYS", "7"))
SEND_UNVERIFIED = os.getenv("SEND_UNVERIFIED", "0") == "1"
MAX_PAGES = int(os.getenv("MAX_PAGES", "8"))
DRY = os.getenv("DRY_RUN", "0") == "1"
CONTACT = os.getenv("CONTACT_EMAIL", "set-CONTACT_EMAIL@example.com")
UA = f"EgyptDealsPersonalBot/1.0 (+mailto:{CONTACT}; personal use, bot, ~1 req/3s)"
DELAY = 3
BASE = "https://www.jumia.com.eg"
HIST_F, SENT_F = "history.json", "sent.json"
TODAY = date.today().isoformat()

rp = urllib.robotparser.RobotFileParser()
def robots_ok(url):
    try:
        if not rp.mtime():
            req = urllib.request.Request(BASE + "/robots.txt", headers={"User-Agent": UA})
            rp.parse(urllib.request.urlopen(req, timeout=20).read().decode().splitlines()); rp.modified()
        return rp.can_fetch(UA, url)
    except Exception:
        return False  # fail closed

def get(url):
    if not robots_ok(url):
        print("robots.txt disallows", url); return ""
    time.sleep(DELAY)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en"})
    return urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")

def num(s):
    m = re.search(r"([\d,]+(?:\.\d+)?)", s or "")
    return float(m.group(1).replace(",", "")) if m else None

def parse_jumia(h):
    out = []
    for art in re.findall(r"<article class=\"prd.*?</article>", h, re.S):
        a = re.search(r'<a href="([^"]+)" class="core"', art)
        name = re.search(r'class="name[^"]*">(.*?)</div>', art, re.S)
        price = re.search(r'class="prc[^"]*">(.*?)</div>', art)
        old = re.search(r'class="old">(.*?)</div>', art)
        sku = re.search(r'data-gtm-id="([^"]+)"', art)
        if not (a and name and price and sku): continue
        p, o = num(price.group(1)), num(old.group(1)) if old else None
        if "-" in (price.group(1) or "") and "EGP" in price.group(1) and re.search(r"EGP[\d,. ]+-", price.group(1)):
            continue  # price ranges: skip
        out.append(dict(store="Jumia", sku=sku.group(1), name=html.unescape(re.sub("<[^>]+>", "", name.group(1))).strip(),
                        url=BASE + a.group(1).split("#")[0], price=p, old=o))
    return out

def collect():
    items = {}
    urls = [f"{BASE}/flash-sales/?price_discount=50-100&page={i}" for i in range(1, MAX_PAGES + 1)]
    urls += [f"{BASE}/flash-sales/?page={i}" for i in range(1, 4)]  # also feeds price history
    for u in urls:
        try: h = get(u)
        except Exception as e: print("fetch fail", u, e); continue
        got = parse_jumia(h)
        print(u, len(got))
        for it in got: items[it["sku"]] = it
    return items


AZ_CHANNEL = os.getenv("AZ_CHANNEL", "AzDealsEG")
AR = str.maketrans("٠١٢٣٤٥٦٧٨٩٬", "0123456789,")
def collect_amazon(last_id):
    """Read the public t.me/s preview of an Amazon.eg deals channel. It posts price + its own tracked
    average price. Affiliate tags of the channel owner are stripped; we link the clean product page."""
    out, before, newest = [], None, last_id
    for _ in range(6 if last_id else 1):  # first run: only the latest page
        url = f"https://t.me/s/{AZ_CHANNEL}" + (f"?before={before}" if before else "")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            time.sleep(DELAY); h = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")
        except Exception as e:
            print("amazon channel fetch fail", e); break
        ids = []
        for b in h.split("tgme_widget_message_wrap")[1:]:
            pid = re.search(r'data-post="[^/"]+/(\d+)"', b)
            t = re.search(r'tgme_widget_message_text[^>]*>(.*?)</div>', b, re.S)
            if not (pid and t): continue
            pid = int(pid.group(1)); ids.append(pid); newest = max(newest, pid)
            if pid <= last_id: continue
            txt = html.unescape(re.sub(r"<[^>]+>", "\n", t.group(1)))
            p = re.search(r"السعر:\s*([\d,٠-٩٬.]+)", txt); a = re.search(r"متوسط السعر:\s*([\d,٠-٩٬.]+)", txt)
            asin = re.search(r"amazon\.eg/dp/([A-Z0-9]{10})", b)
            if not (p and a and asin): continue
            try: P = float(p.group(1).translate(AR).replace(",", "")); A = float(a.group(1).translate(AR).replace(",", ""))
            except ValueError: continue
            cands = [x.strip() for x in txt.split("\n") if x.strip() and "السعر" not in x and "البائع" not in x and "@" not in x and "——" not in x]
            name = max(cands, key=len) if cands else "منتج أمازون"
            out.append(dict(store="Amazon.eg", sku="AMZ-" + asin.group(1), name=re.sub(r"\(⚠️.*?\)", "", name).strip(),
                            url=f"https://www.amazon.eg/dp/{asin.group(1)}", price=P, old=A))
        if not ids or min(ids) <= last_id: break
        before = min(ids)
    return out, newest

def load(f, d):
    try: return json.load(open(f))
    except Exception: return d

def verify(it, hist):
    """Return (status, reason, real_discount%). Does not trust the store's badge or 'was' price."""
    p, o = it["price"], it["old"]
    if not p or not o or o <= p: return "reject", "no old price", 0
    disc = (1 - p / o) * 100
    if disc > 90: return "reject", "implausible >90% (usually a price error or fake)", disc
    rec = [r for r in hist.get(it["sku"], []) if r[0] < TODAY]
    if not rec: return "unverified", "first time seen, no price history yet", disc
    days = (date.fromisoformat(TODAY) - date.fromisoformat(rec[0][0])).days
    olds = [r[2] for r in rec if r[2]]
    if olds and o > 1.15 * min(olds):
        return "reject", f"'was' price was raised (min seen {min(olds):.0f})", disc
    # prices observed outside a sale: highest-density price is our reference
    prices = [r[1] for r in rec]
    ref = statistics.median(prices + olds) if prices else o
    if p > 0.95 * min(prices):  # not actually lower than before
        pass
    real = (1 - p / max(ref, 1e-9)) * 100
    if days < MIN_DAYS: return "unverified", f"only {days}d of history", min(disc, real)
    if real < MIN_DISC: return "reject", f"vs its own history discount is only {real:.0f}%", real
    return "verified", f"{days}d history, usual price ~{ref:.0f}", real

def tg(text):
    if DRY or not os.getenv("TELEGRAM_BOT_TOKEN"):
        print("[DRY]", text, "\n"); return
    data = urllib.parse.urlencode({"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text,
                                   "parse_mode": "HTML", "disable_web_page_preview": "false"}).encode()
    urllib.request.urlopen(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage", data, timeout=30)
    time.sleep(1)

def main():
    items = collect()
    if not items: print("jumia: nothing collected")
    hist, sent = load(HIST_F, {}), load(SENT_F, {})
    amsgs = []
    if os.getenv("AMAZON", "1") == "1":
        last = int(sent.get("_az_last", 0))
        az, newest = collect_amazon(last)
        print("amazon posts parsed", len(az), "newest", newest)
        for it in az:
            d = (1 - it["price"] / it["old"]) * 100 if it["old"] else 0
            if d < MIN_DISC or d > 95 or sent.get(it["sku"]) == it["price"]: continue
            sent[it["sku"]] = it["price"]
            amsgs.append(f"🔶 Amazon.eg - خصم على متوسط السعر (المتوسط من متتبع أسعار خارجي، مش من أمازون)\n<b>{html.escape(it['name'])}</b>\nالسعر: {it['price']:,.0f} جنيه (المتوسط {it['old']:,.0f})\nالخصم: {d:.0f}%\n{it['url']}")
        if last == 0 and newest: newest = newest  # first run: only fresh posts count
        sent["_az_last"] = newest
    stats = {"verified": 0, "unverified": 0, "reject": 0}
    msgs = []
    for it in items.values():
        st, why, d = verify(it, hist)
        stats[st] += 1
        if st == "reject" or (st == "unverified" and not SEND_UNVERIFIED): continue
        if d < MIN_DISC: continue
        if sent.get(it["sku"]) == it["price"]: continue
        tag = "✅ خصم متحقق منه" if st == "verified" else "⚠️ غير متحقق منه (مفيش تاريخ أسعار كفاية)"
        msgs.append((st, d, it["sku"], it["price"], f"{tag}\n<b>{html.escape(it['name'])}</b>\nالسعر: {it['price']:,.0f} جنيه (كان {it['old']:,.0f})\nالخصم الفعلي: {d:.0f}%\n{why}\n{it['url']}"))
    for it in items.values():  # update history (cap 60 entries)
        if not it["price"]: continue
        h = hist.setdefault(it["sku"], [])
        if not h or h[-1][0] != TODAY or h[-1][1] != it["price"]:
            h.append([TODAY, it["price"], it["old"]]); del h[:-60]
    cutoff = (date.today() - timedelta(days=90)).isoformat()
    hist = {k: v for k, v in hist.items() if v[-1][0] >= cutoff}
    for m in amsgs[:int(os.getenv("MAX_PER_RUN", "10"))]: tg(m)
    cap = int(os.getenv("MAX_PER_RUN", "10"))
    chosen = sorted(msgs, key=lambda x: (x[0] != "verified", -x[1]))[:cap]
    for _, _, sku, price, m in chosen:
        tg(m); sent[sku] = price
    json.dump(hist, open(HIST_F, "w")); json.dump(sent, open(SENT_F, "w"))
    print("stats", stats, "jumia_candidates", len(msgs), "jumia_sent", len(chosen), "amazon_sent", min(len(amsgs), int(os.getenv("MAX_PER_RUN", "10"))))

if __name__ == "__main__": sys.exit(main())
