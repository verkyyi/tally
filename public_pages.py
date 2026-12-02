"""Public, crawlable pages: one per number, one per subject (company, accelerator, sector, investor), an index, a sitemap.
They show what a signed-out visitor may see (live for featured numbers, delayed for the rest) and link into the app."""
import html
import json
import os
import re
import threading
import time
from datetime import datetime, timezone

import brand
import core
import db
import i18n
import publication
from i18n import t as tr

SITE = "https://tallycatalog.com"
CUR = {"usd": "$", "eur": "€", "gbp": "£"}


def esc(x):
    return html.escape(str(x if x is not None else ""), quote=True)


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:80] or "number"


def subject(m):
    return (m.get("company") or (m["title"].split(" · ")[0] if " · " in m["title"] else m["title"])).strip()


def shown(m):
    """A number's subject as a page names it: a country or a state in the page's language (i18n.place), anything else as it
    is. subject() stays the key: addresses, logos, grouping."""
    return i18n.place(subject(m))


def fmt(v, unit):
    """(text, unit): 3370000000 USD -> ('$3.37B', '')."""
    if v is None:
        return None, ""
    mt = re.match(r"^(usd|eur|gbp)\b\s*", unit or "", re.I)
    a = abs(v)
    scaled = re.match(r"(mn|bn|thousand|million|billion)\b", (unit or "")[mt.end():] if mt else (unit or ""), re.I)
    if scaled and a >= 1e6:  # a unit that already says its scale: "$3,429,343 mn", never "$3.43M mn"
        t = f"{v:,.0f}"
    elif a >= 1e12:
        t = f"{v / 1e12:.2f}".rstrip("0").rstrip(".") + "T"
    elif a >= 1e9:
        t = f"{v / 1e9:.2f}".rstrip("0").rstrip(".") + "B"
    elif a >= 1e6:
        t = f"{v / 1e6:.2f}".rstrip("0").rstrip(".") + "M"
    else:
        t = f"{v:,.2f}".rstrip("0").rstrip(".") if v != int(v) else f"{int(v):,}"
    cur = CUR[mt.group(1).lower()] if mt else ""
    return ("-" + cur + t[1:] if cur and t.startswith("-") else cur + t), i18n.unit((unit or "")[mt.end():] if mt else (unit or ""))


def when(iso):
    try:
        return i18n.date(datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc))
    except (TypeError, ValueError):
        return None


def spark(pts, w=640, h=120):
    vs = [p["value"] for p in pts if p.get("value") is not None]
    if len(vs) < 2:
        return ""
    mn, mx = min(vs), max(vs)
    r = (mx - mn) or 1
    xy = [(6 + i * (w - 12) / (len(vs) - 1), h - 8 - (v - mn) / r * (h - 16) if mx != mn else h / 2) for i, v in enumerate(vs)]
    d = " ".join(("L" if i else "M") + f"{x:.1f} {y:.1f}" for i, (x, y) in enumerate(xy))
    return (f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="History" style="width:100%;height:{h}px;display:block">'
            f'<path d="{d}" fill="none" stroke="#0e1320" stroke-width="2"/><circle cx="{xy[-1][0]:.1f}" cy="{xy[-1][1]:.1f}" r="4" fill="#2f5bff"/></svg>')


CSS = """:root{--paper:#f5f6f8;--card:#fff;--ink:#0e1320;--mute:#667085;--line:#e1e4ea;--accent:#2f5bff;--up:#0a8f5b;
--mono:ui-monospace,"SF Mono",Menlo,Consolas,monospace;--display:"Inter","SF Pro Display",-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.55 var(--display)}
.wrap{max-width:860px;margin:0 auto;padding:0 24px 64px}header{display:flex;justify-content:space-between;align-items:center;padding:20px 0}
.brand{display:flex;align-items:center;gap:10px;font-weight:700;font-size:22px;letter-spacing:-.02em;text-decoration:none;color:inherit}
a{color:inherit;text-decoration-color:var(--accent);text-underline-offset:3px}
.btn{display:inline-block;padding:10px 18px;border-radius:8px;background:var(--ink);color:#fff;text-decoration:none;font-weight:600;white-space:nowrap}
.btn.ghost{background:transparent;color:var(--ink);border:1px solid var(--line)}
.crumb{font:13px var(--mono);color:var(--mute);margin:18px 0 6px}.crumb a{text-decoration:none}
h1{font-size:clamp(28px,4.4vw,40px);line-height:1.1;letter-spacing:-.03em;margin:0 0 6px}h2{font-size:21px;letter-spacing:-.02em;margin:34px 0 10px}
.q{color:var(--mute);margin:0 0 18px}.lede{font:500 17px/1.5 var(--display);color:var(--ink);margin:-6px 0 18px;max-width:68ch}.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:22px 24px;box-shadow:0 1px 2px rgba(14,19,32,.04)}
.val{font-size:clamp(44px,8vw,68px);font-weight:700;letter-spacing:-.04em;line-height:1;font-variant-numeric:tabular-nums}
.val small{font:15px var(--mono);font-weight:400;color:var(--mute);letter-spacing:0;margin-left:8px}
.meta{font:13px var(--mono);color:var(--mute);margin:10px 0 0}.none{font-size:22px;color:var(--mute);font-weight:500}
blockquote{margin:0;border-left:3px solid var(--accent);padding:2px 0 2px 14px;color:#475467}
ul.rows{list-style:none;margin:0;padding:0}ul.rows li{padding:9px 2px;border-bottom:1px solid var(--line);display:flex;justify-content:space-between;gap:14px}
ul.rows li span{font:13px var(--mono);color:var(--mute);white-space:nowrap}
.val .chip{vertical-align:middle;font-size:13px}.chip{font:600 12px var(--mono);letter-spacing:0;padding:2px 7px;border-radius:999px;margin-left:8px;white-space:nowrap;vertical-align:4px}.chip.up{color:#0a8f5b;background:#e7f6ef}.chip.down{color:#d92d20;background:#fdecea}
.m .dot,.meta .dot{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:5px;vertical-align:1px}.dot.ok{background:#0a8f5b}.dot.late{background:#b7791f}.dot.off{background:#98a2b3}
.t .m{display:flex;justify-content:space-between;gap:8px;flex-wrap:nowrap;margin-top:4px}
.num .m>span,.t .m>span{white-space:nowrap}.num .m>span:last-child,.t .m>span:last-child{overflow:hidden;text-overflow:ellipsis;min-width:0}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:12px}
.t{display:block;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px;text-decoration:none}
.t:hover{border-color:var(--accent)}.t b{display:block;font-size:14px}.t .v{font-size:26px;font-weight:700;letter-spacing:-.03em;margin-top:6px}
.t .v small{font:12px var(--mono);font-weight:400;color:var(--mute);margin-left:6px}.t .m{font:12px var(--mono);color:var(--mute)}
.cta{margin-top:26px;display:flex;gap:10px;flex-wrap:wrap}.cols{columns:3 200px;column-gap:24px}.cols a{display:block;padding:3px 0}
.rgs{display:inline-flex;gap:4px;font:13px var(--mono)}.rg{padding:3px 9px;border-radius:7px;text-decoration:none;color:var(--mute)}.rg.on{background:var(--ink);color:#fff}
.emb{position:relative}.emb summary{list-style:none;cursor:pointer}.emb summary::-webkit-details-marker{display:none}
.embbox{margin-top:10px;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px;max-width:680px}
.embbox pre{white-space:pre-wrap;word-break:break-all;font:12px/1.5 var(--mono);background:var(--paper);border-radius:8px;padding:9px 10px;margin:4px 0 12px}
.sbox{position:relative;flex:1 1 220px;max-width:360px;min-width:0}.sbox input{width:100%;font:15px var(--display);padding:9px 12px;border-radius:9px;border:1px solid var(--line);background:var(--card);color:var(--ink)}
.sbox input:focus{outline:2px solid var(--accent);outline-offset:1px}
.sug{position:absolute;left:0;right:0;top:calc(100% + 6px);min-width:300px;background:var(--card);border:1px solid var(--line);border-radius:12px;box-shadow:0 12px 32px rgba(14,19,32,.14);z-index:9;overflow:hidden;text-align:left}
.sug a{display:flex;justify-content:space-between;gap:14px;padding:10px 14px;text-decoration:none;border-bottom:1px solid var(--line);font-size:15px}.sug a:last-child{border-bottom:0}
.sug .sgh{padding:8px 14px 4px;font:600 11px var(--mono);letter-spacing:.06em;text-transform:uppercase;color:var(--mute);background:#fafbfc;border-bottom:1px solid var(--line)}
.sug i.chip{font:500 12px var(--mono);font-style:normal;color:var(--mute);border:1px solid var(--line);border-radius:6px;padding:1px 6px;margin-left:6px;white-space:nowrap}
.sug small{display:block;font:12px var(--mono);color:var(--mute);margin-top:2px}.sug i.ti~small{margin-left:25px}
.sug i.ti{display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;margin-right:7px;border-radius:5px;font:600 10px var(--mono);font-style:normal;vertical-align:-3px;background:#eef0f4;color:#475467}
.sug .ti-listed{background:#e8efff;color:#2f5bff}.sug .ti-private{background:#f3eaff;color:#7a3ff2}.sug .ti-country{background:#e6f6ee;color:#0a8f5b}.sug .ti-state{background:#e5f4f7;color:#0b7285}.sug .ti-project{background:#fff1e6;color:#c4520a}.sug .ti-model{background:#fdeaf1;color:#c4255c}
.sug a:hover,.sug a.sel{background:#eaf0ff}.sug a span{min-width:0}.sug a em{font-style:normal;font-weight:600;font-variant-numeric:tabular-nums;white-space:nowrap}.sug a.new{color:var(--accent);font-weight:600}.sug a.new em,.sug a.board em{font-weight:400;color:var(--mute);font-size:13px}
.share{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}.share a,.share button{font:14px var(--display);padding:6px 13px;border:1px solid var(--line);border-radius:999px;background:var(--card);color:var(--ink);text-decoration:none;cursor:pointer}
.share a:hover,.share button:hover{border-color:var(--accent);color:var(--accent)}
.num{display:flex;flex-direction:column;gap:4px;background:var(--card);border:1px solid var(--line);border-radius:14px;padding:15px 17px 11px;text-decoration:none;min-width:0}
.num:hover{border-color:var(--accent)}.num b{font-size:15px;font-weight:600;display:flex;justify-content:space-between;gap:8px;align-items:baseline}
.num b i{font:11px var(--mono);font-style:normal;color:var(--accent);background:#eaf0ff;border-radius:999px;padding:2px 8px;white-space:nowrap}
.num .v{font-size:30px;font-weight:700;letter-spacing:-.035em;line-height:1.1;font-variant-numeric:tabular-nums;display:flex;flex-wrap:wrap;align-items:baseline;row-gap:4px;min-width:0}.num .v .chip{position:relative;top:-4px}.num .v small{font:12px var(--mono);font-weight:400;color:var(--mute);letter-spacing:0;margin-left:6px}
.num .m{font:12px var(--mono);color:var(--mute);display:flex;justify-content:space-between;gap:8px;flex-wrap:nowrap;margin-top:auto}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:12px}
ol.steps{margin:0;padding-left:22px;font-size:14px;color:#344054}ol.steps li{padding:2px 0;word-break:break-word}ol.steps li.chk{list-style:none;margin-left:-22px;color:var(--ink)}
.run{margin-top:16px}.phases{display:flex;gap:6px;flex-wrap:wrap;margin:0 0 14px;padding:0;list-style:none}
.phases li{display:flex;align-items:center;gap:7px;font:13px var(--display);color:var(--mute);padding:5px 11px 5px 8px;border:1px solid var(--line);border-radius:999px;background:var(--card);transition:color .3s,border-color .3s,background .3s}
.phases li i{width:16px;height:16px;border-radius:50%;border:2px solid var(--line);display:grid;place-items:center;font:700 10px var(--display);font-style:normal;color:#fff;flex:none;transition:background .3s,border-color .3s}
.phases li.done{color:var(--ink)}.phases li.done i{background:var(--up);border-color:var(--up)}.phases li.done i::before{content:"✓"}
.phases li.now{color:var(--ink);border-color:var(--accent);background:#eaf0ff}.phases li.now i{border-color:var(--accent);border-top-color:transparent;animation:spin .8s linear infinite}
.phases li.bad i{background:#d92d20;border-color:#d92d20}.phases li.bad i::before{content:"×"}
.runhead{display:flex;justify-content:space-between;gap:12px;align-items:baseline;font:13px var(--mono);color:var(--mute);margin-bottom:8px}
.feed{list-style:none;margin:0;padding:0;border-left:2px solid var(--line);margin-left:9px}
.feed li{position:relative;padding:5px 0 5px 20px;font-size:14.5px;color:#344054;word-break:break-word;animation:stepin .35s ease-out both}
.feed li::before{content:"";position:absolute;left:-6px;top:11px;width:10px;height:10px;border-radius:50%;background:var(--card);border:2px solid #c9ced8}
.feed li.ok::before{background:var(--up);border-color:var(--up)}.feed li.no::before{background:#d92d20;border-color:#d92d20}
.feed li.live{color:var(--ink)}.feed li.live::before{border-color:var(--accent);background:var(--accent);animation:pulse 1.2s ease-in-out infinite}
.feed li .av{display:inline-grid;place-items:center;width:18px;height:18px;border-radius:5px;font:700 10px var(--display);color:#fff;margin-right:7px;vertical-align:-3px}
.feed li a{text-decoration-color:#c9ced8}button.more{font:13px var(--mono);color:var(--mute);cursor:pointer;padding:2px 0 6px 29px;background:none;border:0;text-decoration:underline;text-decoration-color:#c9ced8;text-underline-offset:3px}button.more:hover{color:var(--ink)}
.think{display:inline-block;margin-left:8px;font:13px var(--mono);background:linear-gradient(90deg,#98a2b3 0%,#0e1320 50%,#98a2b3 100%);background-size:200% 100%;-webkit-background-clip:text;background-clip:text;color:transparent;animation:shimmer 1.6s linear infinite}
.srcs{display:flex;gap:6px;flex-wrap:wrap;margin:12px 0 0}.srcs span{font:12px var(--mono);color:var(--mute);border:1px solid var(--line);border-radius:999px;padding:3px 9px;background:var(--card);animation:stepin .35s ease-out both}
.skel{margin-top:14px;border:1px dashed var(--line);border-radius:14px;padding:18px 20px}.skel b,.skel u{display:block;border-radius:6px;background:linear-gradient(90deg,#eceef2 25%,#f7f8fa 50%,#eceef2 75%);background-size:200% 100%;animation:shimmer 1.4s linear infinite;text-decoration:none}
.skel b{height:14px;width:42%}.skel u{height:40px;width:30%;margin-top:12px}.skel u+u{height:64px;width:100%}
.reveal{animation:rise .5s cubic-bezier(.2,.8,.2,1) both}.reveal .pts tr{animation:stepin .4s ease-out both}
.drawline{stroke-dasharray:var(--len);stroke-dashoffset:var(--len);animation:draw 1.1s .25s ease-out forwards}
@keyframes spin{to{transform:rotate(360deg)}}@keyframes pulse{0%,100%{box-shadow:0 0 0 0 rgba(47,91,255,.45)}50%{box-shadow:0 0 0 6px rgba(47,91,255,0)}}
@keyframes shimmer{to{background-position:-200% 0}}@keyframes stepin{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
@keyframes rise{from{opacity:0;transform:translateY(12px) scale(.985)}to{opacity:1;transform:none}}@keyframes draw{to{stroke-dashoffset:0}}
@media (prefers-reduced-motion: reduce){.feed li,.srcs span,.reveal,.reveal .pts tr{animation:none}.phases li.now i,.feed li.live::before,.think,.skel b,.skel u{animation:none}.drawline{animation:none;stroke-dashoffset:0}}
.usebox pre{white-space:pre-wrap;word-break:break-word;font:13px/1.5 var(--mono);background:var(--paper);border-radius:8px;padding:10px 12px;margin:0 0 10px}
table.pts{border-collapse:collapse;width:100%;font-size:15px}table.pts td,table.pts th{text-align:left;padding:8px 6px;border-bottom:1px solid var(--line);vertical-align:top}
table.pts th{font:12px var(--mono);color:var(--mute);font-weight:400;text-transform:uppercase;letter-spacing:.06em}table.pts td:nth-child(2){font-weight:600;font-variant-numeric:tabular-nums;white-space:nowrap}
table.pts td:first-child{white-space:nowrap;color:var(--mute);font:13px var(--mono)}
.chips{display:flex;gap:8px;flex-wrap:wrap}.chips a{padding:6px 13px;border:1px solid var(--line);border-radius:999px;background:var(--card);text-decoration:none;font-size:15px}.chips a:hover{border-color:var(--accent);color:var(--accent)}
.valrow{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;flex-wrap:wrap}
.follow{font:600 16px var(--display);padding:11px 22px;border-radius:9px;border:1px solid var(--accent);background:var(--accent);color:#fff;cursor:pointer}
.follow.on{background:var(--card);color:var(--accent)}.follow:focus-visible{outline:2px solid var(--ink);outline-offset:2px}
.signin{margin-top:12px;border:1px solid var(--line);border-radius:12px;padding:14px 16px;background:var(--paper)}.signin p{margin:0 0 10px;font-size:15px}
footer{margin-top:48px;padding-top:16px;border-top:1px solid var(--line);color:var(--mute);font-size:14px}"""


LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"
KINDS = {"source_history": "from the source's records", "backfill": "computed from entry dates", "period": "total for the period"}


LICENSE_SCOPE = ("CC BY 4.0 covers Tally's own work: the compilation, its structure, labels and notes. Tally claims no rights in the facts themselves, "
                 "and text quoted from a source remains that source's. Every value names where it was reported.")


def _hiring_lede(rows):
    top = rows[:3]
    say = lambda m, a, b, x: f'{subject(m)} lists {b["value"]:,.0f} open roles, {x:.1f} times the {a["value"]:,.0f} it listed in {_utc(a["at"]).strftime("%B %Y")}'
    return "; ".join(say(*r) for r in top) + "." if top else ""


def hiring_page(rows, cards):
    """A finding from the record: which AI and developer-tool companies list more open roles than a year ago, and by how much."""
    up = [r for r in rows if r[3] > 1.05]
    down = [r for r in rows if r[3] < 0.95]
    line = lambda m, a, b, x: (f'<tr><td><a href="{number_path(m)}"><b>{esc(subject(m))}</b></a></td><td>{a["value"]:,.0f} <span style="color:#667085">({_utc(a["at"]).strftime("%b %Y")})</span></td>'
                               f'<td>{b["value"]:,.0f}</td><td style="white-space:nowrap;font-weight:600;color:{"#0a8f5b" if x > 1.05 else "#d92d20" if x < 0.95 else "inherit"}">{"×%.1f" % x if x >= 1.5 else "%+.0f%%" % ((x - 1) * 100)}</td></tr>')
    asof = when(max(r[2]["at"] for r in rows)) if rows else ""
    body = ('<div class="crumb"><a href="/findings">Findings</a> / AI hiring</div>'
            '<h1 style="margin-top:8px">Who is hiring fastest in AI: open roles now and a year ago</h1>'
            f'<p class="lede">{esc(_hiring_lede(rows))}</p>'
            f'<p class="q">{len(rows)} AI and developer-tool companies whose public job boards Tally has a reading for from a year ago: {len(up)} list more roles than then, {len(down)} fewer. '
            f'Counted from each company\'s own job board; updated daily, latest reading {esc(asof)}.</p>'
            + share_bar("/findings/ai-hiring", "Who is hiring fastest in AI: " + _hiring_lede(rows[:2]))
            + '<div style="overflow-x:auto;margin-top:14px"><table class="pts"><tr><th>Company</th><th>About a year ago</th><th>Now</th><th>Change</th></tr>' + "".join(line(*r) for r in rows) + '</table></div>'
            + (f'<h2 style="margin:28px 0 10px">The six fastest, month by month</h2><div class="cards">{"".join(landing_card(m, t, pts) for m, t, pts in cards)}</div>' if cards else "")
            + '<h2 style="margin:28px 0 8px">How this is counted</h2><p class="q">Each figure is the number of postings on the company\'s public job board (Greenhouse, Ashby or Lever), every team and location. '
            'Today\'s count is read from the board once a day; the past comes from copies of the same board kept by the Internet Archive, at most one a month. '
            '"About a year ago" is the reading closest to twelve months before the latest one, never more than 75 days off, and its month is shown. '
            'Companies that listed fewer than ten roles then are left out, as are companies whose board has no archived copy from that time. '
            'A posting is not a hire: one posting can stand for several openings, and boards are pruned at different rhythms.</p>'
            '<p class="q">Free to quote and chart with a link to this page (CC BY 4.0). Every row opens the full history, with a source for each point and a CSV.</p>'
            '<div class="cta"><a class="btn" href="/top">Rankings</a><a class="btn ghost" href="/findings">More findings</a></div>')
    desc = ("Open roles at AI and developer-tool companies, now and a year ago, from each company's own job board. " + _hiring_lede(rows[:2]))[:300]
    return shell("Who is hiring fastest in AI: open roles now vs a year ago | Tally", desc, "/findings/ai-hiring", body)


def _stars_lede(rows):
    say = lambda m, a, b, x: f'{subject(m)} has {b["value"]:,.0f} GitHub stars, {"%.1f times" % x if x >= 1.5 else "%.0f%% more than" % ((x - 1) * 100)} the {a["value"]:,.0f} it had in {_utc(a["at"]).strftime("%B %Y")}'
    return "; ".join(say(*r) for r in rows[:3]) + "." if rows else ""


def stars_page(rows, cards):
    """A finding from the record: which open-source projects gained GitHub stars fastest over the past year."""
    gained = sorted(rows, key=lambda r: r[1]["value"] - r[2]["value"])[:3]
    line = lambda m, a, b, x: (f'<tr><td><a href="{number_path(m)}"><b>{esc(subject(m))}</b></a></td><td>{a["value"]:,.0f} <span style="color:#667085">({_utc(a["at"]).strftime("%b %Y")})</span></td>'
                               f'<td>{b["value"]:,.0f}</td><td style="white-space:nowrap">+{b["value"] - a["value"]:,.0f}</td>'
                               f'<td style="white-space:nowrap;font-weight:600;color:{"#0a8f5b" if x > 1.005 else "inherit"}">{"×%.1f" % x if x >= 1.5 else "%+.0f%%" % ((x - 1) * 100)}</td></tr>')
    asof = when(max(r[2]["at"] for r in rows)) if rows else ""
    most = "; ".join(f'{subject(m)} +{b["value"] - a["value"]:,.0f}' for m, a, b, _ in gained)
    body = ('<div class="crumb"><a href="/findings">Findings</a> / Open-source stars</div>'
            '<h1 style="margin-top:8px">The fastest-growing open-source AI and developer projects: GitHub stars now and a year ago</h1>'
            f'<p class="lede">{esc(_stars_lede(rows))}</p>'
            f'<p class="q">{len(rows)} open-source projects Tally has a star count for from a year ago, ranked by how many times over they grew. The most stars added outright: {esc(most)}. '
            f'Updated daily, latest reading {esc(asof)}.</p>'
            + share_bar("/findings/open-source-stars", "Fastest-growing open-source projects by GitHub stars: " + _stars_lede(rows[:2]))
            + '<div style="overflow-x:auto;margin-top:14px"><table class="pts"><tr><th>Project</th><th>About a year ago</th><th>Now</th><th>Added</th><th>Change</th></tr>' + "".join(line(*r) for r in rows) + '</table></div>'
            + (f'<h2 style="margin:28px 0 10px">The six fastest, over their whole history</h2><div class="cards">{"".join(landing_card(m, t, pts) for m, t, pts in cards)}</div>' if cards else "")
            + '<h2 style="margin:28px 0 8px">How this is counted</h2><p class="q">Today\'s star count is read from GitHub once a day. The past is the exact count shown on copies of the repository\'s page kept by the Internet Archive, at most one a month. '
            '"About a year ago" is the reading closest to twelve months before the latest one, never more than 75 days off, and its month is shown. '
            'Projects with fewer than 1,000 stars then are left out, as are projects with no archived copy from that time. '
            'Stars measure attention, not use: for use, each project\'s page also has its weekly npm or PyPI downloads where it has a package.</p>'
            '<p class="q">Free to quote and chart with a link to this page (CC BY 4.0). Every row opens the full history, with a source for each point and a CSV.</p>'
            '<div class="cta"><a class="btn" href="/top/github-stars">All projects by stars</a><a class="btn ghost" href="/findings">More findings</a></div>')
    desc = ("GitHub stars for open-source AI and developer projects, now and a year ago. " + _stars_lede(rows[:2]))[:300]
    return shell("Fastest-growing open-source AI and developer projects by GitHub stars | Tally", desc, "/findings/open-source-stars", body)


def _money(m, v):
    return " ".join(x for x in fmt(v, m.get("unit")) if x)


def _valuations_lede(rows):
    say = lambda m, a, b, x: f'{subject(m)} is valued at {_money(m, b["value"])} ({_utc(b["at"]).strftime("%B %Y")}), {"%.1f times" % x if x >= 1.5 else ("%.0f%% above" % ((x - 1) * 100) if x >= 1 else "%.0f%% below" % ((1 - x) * 100))} the {_money(m, a["value"])} that stood a year ago'
    return "; ".join(say(*r) for r in rows[:3]) + "." if rows else ""


def valuations_page(rows, cards):
    """A finding from the record: how far private-company valuations moved in a year."""
    line = lambda m, a, b, x: (f'<tr><td><a href="{number_path(m)}"><b>{esc(subject(m))}</b></a></td><td>{esc(_money(m, a["value"]))} <span style="color:#667085">(set {_utc(a["at"]).strftime("%b %Y")})</span></td>'
                               f'<td>{esc(_money(m, b["value"]))} <span style="color:#667085">({_utc(b["at"]).strftime("%b %Y")})</span></td>'
                               f'<td style="white-space:nowrap;font-weight:600;color:{"#0a8f5b" if x > 1.005 else ("#c0392b" if x < 0.995 else "inherit")}">{"×%.1f" % x if x >= 1.5 else "%+.0f%%" % ((x - 1) * 100)}</td></tr>')
    up, down = [r for r in rows if r[3] > 1], [r for r in rows if r[3] < 1]
    fell = ("Lower than a year ago: " + ", ".join(subject(m) for m, _, _, _ in down) + ". ") if down else ""
    body = ('<div class="crumb"><a href="/findings">Findings</a> / Valuations</div>'
            '<h1 style="margin-top:8px">How far private AI and software valuations moved in a year</h1>'
            f'<p class="lede">{esc(_valuations_lede(rows))}</p>'
            f'<p class="q">{len(rows)} private companies whose valuation was set again in the past twelve months, each against the valuation that stood a year ago. {len(up)} are higher. {esc(fell)}'
            'Rebuilt from the record every day.</p>'
            + share_bar("/findings/ai-valuations", "Private AI valuations, now vs a year ago: " + _valuations_lede(rows[:2]))
            + '<div style="overflow-x:auto;margin-top:14px"><table class="pts"><tr><th>Company</th><th>A year ago</th><th>Latest</th><th>Change</th></tr>' + "".join(line(*r) for r in rows) + '</table></div>'
            + (f'<h2 style="margin:28px 0 10px">The six biggest step-ups, over their whole history</h2><div class="cards">{"".join(landing_card(m, t, pts) for m, t, pts in cards)}</div>' if cards else "")
            + '<h2 style="margin:28px 0 8px">How this is counted</h2><p class="q">A valuation is the figure reported with a funding round, a share sale or an acquisition, read from the announcement or the news report that carried it; nothing is estimated. '
            '"A year ago" is the last valuation on record dated at least twelve months before today, with the month it was set. '
            'A company appears only if a newer valuation was reported within the past twelve months; companies with a single valuation on record, or none that old, are left out. '
            'Valuations of private companies are reported, not audited, and a price paid for a small share sale can differ from a full round. '
            'A round missing from the record makes the change look larger than it was: <a href="/corrections">tell us</a> if you see one.</p>'
            '<p class="q">Free to quote and chart with a link to this page (CC BY 4.0). Every row opens the full history, with a source for each point and a CSV.</p>'
            '<div class="cta"><a class="btn" href="/top">Rankings</a><a class="btn ghost" href="/findings">More findings</a></div>')
    desc = ("Private AI and software company valuations, now and a year ago, each from the round that set it. " + _valuations_lede(rows[:2]))[:300]
    return shell("Private AI valuations now vs a year ago: who multiplied fastest | Tally", desc, "/findings/ai-valuations", body)



def _span(a, b):
    """'17 months' between two points, or '2 years' once it is longer than two."""
    n = (_utc(b["at"]).year - _utc(a["at"]).year) * 12 + _utc(b["at"]).month - _utc(a["at"]).month
    return f"{n} month{'s' if n != 1 else ''}" if n <= 24 else f"{n // 12} years"


def _revenue_lede(rows):
    say = lambda m, a, b, x: (f'{subject(m)} reported {_money(m, b["value"])} ({m["title"].split(" · ", 1)[1]}, {_utc(b["at"]).strftime("%B %Y")}), '
                              f'up from {_money(m, a["value"])} {_span(a, b)} earlier')
    return "; ".join(say(*r) for r in rows[:3]) + "." if rows else ""


def revenue_page(rows, cards):
    """A finding from the record: private AI and software companies' reported revenue run-rates, first and latest on record."""
    line = lambda m, a, b, x: (f'<tr><td><a href="{number_path(m)}"><b>{esc(subject(m))}</b></a> <span style="color:#667085">{esc(m["title"].split(" · ", 1)[1])}</span></td>'
                               f'<td>{esc(_money(m, a["value"]))} <span style="color:#667085">({_utc(a["at"]).strftime("%b %Y")})</span></td>'
                               f'<td>{esc(_money(m, b["value"]))} <span style="color:#667085">({_utc(b["at"]).strftime("%b %Y")})</span></td>'
                               f'<td style="white-space:nowrap;font-weight:600;color:{"#0a8f5b" if x > 1.005 else ("#c0392b" if x < 0.995 else "inherit")}">{"×%.1f" % x if x >= 1.5 else "%+.0f%%" % ((x - 1) * 100)}</td>'
                               f'<td style="color:#667085;white-space:nowrap">{esc(_span(a, b))}</td></tr>')
    body = ('<div class="crumb"><a href="/findings">Findings</a> / Revenue</div>'
            '<h1 style="margin-top:8px">AI companies\' revenue run-rates: first and latest on record</h1>'
            f'<p class="lede">{esc(_revenue_lede(rows))}</p>'
            f'<p class="q">{len(rows)} private (or newly listed) AI and software companies with at least two reported revenue figures, largest first. '
            'Each figure keeps the name its source gave it: ARR, run-rate and annualized revenue are not the same measure and are not merged. Rebuilt from the record every day.</p>'
            + share_bar("/findings/ai-revenue", "AI companies' revenue run-rates, every figure sourced: " + _revenue_lede(rows[:2]))
            + '<div style="overflow-x:auto;margin-top:14px"><table class="pts"><tr><th>Company · figure</th><th>First on record</th><th>Latest</th><th>Change</th><th>Over</th></tr>' + "".join(line(*r) for r in rows) + '</table></div>'
            + '<p class="q" style="margin-top:10px"><a href="/findings/ai-revenue.csv">Download every point with its source (CSV)</a></p>'
            + (f'<h2 style="margin:28px 0 10px">The six largest, over their whole history</h2><div class="cards">{"".join(landing_card(m, t, pts) for m, t, pts in cards)}</div>' if cards else "")
            + '<h2 style="margin:28px 0 8px">How this is counted</h2><p class="q">Private companies do not publish audited revenue. Each figure here is what a company, its filing, '
            'or a report citing people familiar with it stated, read from that page; nothing is estimated by Tally. A run-rate is usually a recent month or quarter multiplied out to a year, '
            'and ARR counts subscriptions only, so neither is the same as a year\'s revenue. A figure missing from the record makes growth look faster or slower than it was: '
            '<a href="/corrections">tell us</a> if you see one.</p>'
            '<p class="q">Free to quote and chart with a link to this page (CC BY 4.0). Every row opens the full history, with a source for each point.</p>'
            '<div class="cta"><a class="btn" href="/findings/ai-valuations">Valuations in a year</a><a class="btn ghost" href="/findings">More findings</a></div>')
    desc = ("Reported ARR and run-rate revenue of private AI companies, first and latest on record, each with its source. " + _revenue_lede(rows[:2]))[:300]
    return shell("AI company revenue run-rates: ARR history with sources | Tally", desc, "/findings/ai-revenue", body)


GLAMA = "https://glama.ai/mcp/connectors/io.github.verkyyi/tally"
MCP_REGISTRY = "https://registry.modelcontextprotocol.io/v0/servers?search=io.github.verkyyi/tally"


def agents_page():
    """How an assistant or a script reads the record: the MCP server, the JSON and CSV addresses, and where the server is listed."""
    body = ('<h1 style="margin-top:22px">Tally for AI agents</h1>'
            '<p class="lede">The whole record is open to assistants and scripts: an MCP server with no key, and a JSON and CSV address for every number. '
            'Every value comes with its date and the page it was read from, so an answer can cite it.</p>'
            '<h2>Connect over MCP</h2>'
            f'<p class="q">Server: <code>{SITE}/mcp</code> (streamable HTTP, read-only, no key). Tools: <code>search_numbers</code>, <code>get_number</code>, '
            '<code>get_history</code>, <code>get_value_on</code>, <code>get_company</code>, <code>what_moved_this_week</code>.</p>'
            f'<pre>claude mcp add --transport http tally {SITE}/mcp</pre>'
            '<p class="q">Any client that speaks streamable HTTP can use the same address: Claude Desktop, Cursor, VS Code, ChatGPT connectors.</p>'
            '<h2>Where the server is listed</h2>'
            f'<p class="q"><a href="{GLAMA}" rel="noopener"><img src="{GLAMA}/badges/score.svg" alt="Tally MCP connector on Glama" height="20" style="vertical-align:middle"></a> '
            f'<a href="{GLAMA}" rel="noopener">Tally on Glama</a> (tools, quality score, try it in the MCP Inspector) · '
            f'<a href="{MCP_REGISTRY}" rel="noopener">official MCP Registry</a> (<code>io.github.verkyyi/tally</code>)</p>'
            '<h2>Without MCP</h2><ul>'
            f'<li>Search: <code>{SITE}/search.json?q=anthropic+valuation</code></li>'
            f'<li>One number: <code>{SITE}/n/&lt;id&gt;.json</code>, its history as CSV at <code>/n/&lt;id&gt;/history.csv</code>, a past value with <code>?on=YYYY-MM-DD</code></li>'
            f'<li>A company: <code>{SITE}/c/anthropic.json</code></li>'
            f'<li>The whole record: <a href="/data/numbers.csv">numbers.csv</a> and <a href="/data/history.csv">history.csv</a>; the guide for models is <a href="/llms.txt">llms.txt</a></li></ul>'
            '<p class="q">Free to use with a link back (CC BY 4.0). When you quote a value, cite the number\'s page.</p>')
    return shell("Tally for AI agents: MCP server and data addresses | Tally",
                 "Connect an assistant to Tally's record of company and open-source numbers over MCP (no key), or read any number as JSON or CSV, with its source.", "/agents", body)

REQUEST_STATES = {"received": "Received. Research starts in a moment.", "researching": "Being researched now.",
                  "delivered": "Delivered. Every point below is on record with its source.", "unverified": "Not delivered: the figures could not be verified."}


def request_page():
    """Ask for a company's numbers: one sentence in, a sourced history out."""
    body = ('<h1 style="margin-top:22px">Ask for a company\'s numbers</h1>'
            '<p class="lede">Name a company, or a figure about one. Tally researches it, checks every point against the page it came from, and hands back the history with its sources.</p>'
            '<div class="card"><form id="rq" name="rq" onsubmit="return send(event)"><input name="text" maxlength="200" required placeholder="Figure AI — or — Duolingo daily active users" '
            'style="width:100%;font:17px var(--display);padding:12px 14px;border-radius:9px;border:1px solid var(--line)">'
            '<input name="email" type="email" maxlength="200" placeholder="Email (optional): one message when it is ready" '
            'style="width:100%;font:15px var(--display);padding:10px 14px;border-radius:9px;border:1px solid var(--line);margin-top:10px">'
            '<input name="site" tabindex="-1" autocomplete="off" style="position:absolute;left:-9999px" aria-hidden="true">'
            '<div class="cta" style="margin-top:14px"><button class="btn" style="border:0;cursor:pointer;font:600 16px var(--display)">Ask Tally</button></div><p class="meta" id="rqm"></p></form></div>'
            '<h2>What you get</h2><ul><li><b>A company</b>: its standard figures (valuation, funding, revenue, headcount where public) and any other figure with a dated public record.</li>'
            '<li><b>A figure</b>: its history as dated points, each with the source page and the sentence that states it, a chart, and a file to download.</li>'
            '<li><b>Or a plain answer</b> that it could not be verified, with what was found.</li></ul>'
            '<p class="q">Results are published in the open record. An email address, if you give one, is used for that one message and then erased. Samples: <a href="/c/duolingo/daily-active-users">Duolingo daily active users</a>, '
            '<a href="/c/perplexity">Perplexity</a>, <a href="/findings/ai-valuations">AI valuations in a year</a>. See <a href="/coverage">what is covered today</a>.</p>'
            '<script>async function send(e){e.preventDefault();const f=e.target,m=document.getElementById("rqm");m.textContent="Sending…";'
            'const r=await fetch("/api/request",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({text:f.text.value,site:f.site.value,email:f.email.value})});'
            'const d=await r.json().catch(()=>({}));if(r.ok&&d.path){location.href=d.path}else{m.textContent=d.detail||"That did not go through. Try again in a moment."}return false}'
            'const q0=new URLSearchParams(location.search).get("q");if(q0){const f=document.forms.rq;f.text.value=q0.slice(0,200);'
            'if(document.referrer.startsWith(location.origin))f.requestSubmit()}</script>')
    return shell("Ask for a company's numbers, with sources | Tally", "Name a company or a figure about one. Tally researches it and hands back the history, every point with its source.", "/request", body)


def request_status_page(r, state=None):
    """A request as it is researched: the steps appear as they happen, the results as they are written."""
    st = state or {"state": REQUEST_STATES.get(r["status"], r["status"]), "note": r.get("note") or "", "steps": [], "links": [l for l in (r.get("links") or "").split("\n") if l.startswith("/")], "status": r["status"]}
    steps = "".join(f'<li class="ok">{esc(x)}</li>' for x in st["steps"])
    links = "".join(f'<li><a href="{esc(l)}">{esc(SITE + l)}</a></li>' for l in st["links"])
    live = st["status"] in ("received", "researching")
    body = (f'<div class="crumb"><a href="/">Tally</a> / Research</div><h1>{esc(r["text"])}</h1>'
            f'<p class="lede" id="rs">{esc(st["state"])}{"<span class=think>working</span>" if live else ""}</p><p id="rn">{esc(st["note"])}</p>'
            f'<ul id="rl">{links}</ul><div class="grid" id="rg" style="margin:10px 0 16px"></div><ul class="feed" id="rf">{steps}</ul>'
            f'<p class="meta">Asked {esc((r.get("created_at") or "")[:10])}. Keep this page\'s address: the result appears here.</p>'
            '<div class="cta"><a class="btn ghost" href="/">Search another</a></div>')
    if live:
        body += ('<script>const E=s=>s.replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",\'"\':"&quot;"}[c]));let seen=-1;'
                 'async function tick(){try{const d=await (await fetch(location.pathname+".json",{cache:"no-store"})).json();const on=d.status=="received"||d.status=="researching";'
                 'document.getElementById("rs").innerHTML=E(d.state)+(on?\'<span class="think">working</span>\':"");document.getElementById("rn").textContent=d.note;'
                 'document.getElementById("rl").innerHTML=d.links.map(l=>\'<li><a href="\'+E(l)+\'">\'+E(location.origin+l)+"</a></li>").join("");'
                 'document.getElementById("rg").innerHTML=(d.figures||[]).map(f=>\'<a class="t" href="\'+E(f.path)+\'"><b>\'+E(f.figure)+\'</b><div class="v">\'+E(f.value)+\'</div>\'+f.spark+\'<div class="m"><span>\'+f.points+\' points</span></div></a>\').join("");if(d.steps.length!=seen){seen=d.steps.length;document.getElementById("rf").innerHTML=d.steps.map((x,i)=>\'<li class="\'+(on&&i==d.steps.length-1?"live":"ok")+\'">\'+E(x)+"</li>").join("")}'
                 'if(!on){if(d.status=="delivered")location.reload();return}}catch(e){}setTimeout(tick,2000)}tick()</script>')
    return shell("Your request | Tally", "The state of a research request.", f"/request/{r['token']}", body).replace('<meta name="twitter:card"', '<meta name="robots" content="noindex"><meta name="twitter:card"', 1)


def delivery_page(r, state, name, rows):
    """What a research request hands back: the company's figures in one table, what the record says about them in plain
    sentences, what could not be verified, and the files. rows: [(metric, tile, points)]."""
    rows = sorted(rows, key=lambda x: (-len(x[2]), x[0]["title"]))
    held = [(m, t, pts) for m, t, pts in rows if t.get("value") is not None]
    points = sum(len(pts) for _, _, pts in held)
    says = [x for x in (story(m, pts) for m, _, pts in held) if x][:5]
    trs = ""
    for m, t, pts in rows:
        txt, unit = fmt(t.get("value"), t.get("unit"))
        figure = m["title"].split(" · ", 1)[-1]
        last = pts[-1]["at"][:10] if pts else ""
        latest = (esc(txt) + (f' <small style="font:12px var(--mono);color:#667085;font-weight:400">{esc(unit)}</small>' if unit else "")) if txt else '<span style="color:#98a2b3;font-weight:400">no value yet</span>'
        trs += (f'<tr><td style="font:15px var(--display);color:var(--ink)"><a href="{number_path(m)}">{esc(figure)}</a></td>'
                f'<td>{latest}</td>'
                f'<td style="font:13px var(--mono);color:var(--mute);font-weight:400">{esc(last)}</td><td style="font-weight:400">{len(pts)}</td>'
                f'<td style="width:170px">{spark(pts, 160, 34) if len(pts) > 1 else ""}</td>'
                f'<td style="font-weight:400"><a href="{number_path(m)}/history.csv">CSV</a></td></tr>')
    sub = subject_path(name)
    looked = ""
    try:
        n = json.loads(r.get("now") or "null")
    except ValueError:
        n = None
    if n:  # looked up for this reader alone, shown here and nowhere else
        txt, unit = fmt(n["value"], n["unit"])
        shares = next((t["value"] for m, t, _ in rows if m["title"].lower().endswith("· shares outstanding") and t.get("value")), None)
        worth = f' At {fmt(shares, "shares")[0]} shares outstanding, as last filed, that is a market value of about {fmt(n["value"] * shares, n["unit"])[0]}.' if shares else ""
        host = re.sub(r"^www\.", "", re.sub(r"^https?://([^/]+).*$", r"\1", n["url"]))
        looked = (f'<div class="card" style="margin:14px 0"><b>Looked up for you: {esc(n["label"])} {esc(txt)}{(" " + esc(unit)) if unit else ""}</b> <b style="color:#b54708">at the close of {esc(n["date"])}</b>, '
                  f'from <a href="{esc(n["url"])}" rel="nofollow noopener" target="_blank">{esc(host)}</a>.{esc(worth)}'
                  '<div class="meta" style="margin-top:6px">Read when you asked, for this page only. It is not part of Tally\'s public record and is not kept up to date.</div></div>')
    body = (f'<div class="crumb"><a href="/">Tally</a> / Research</div><h1>{esc(name)}: the numbers on record</h1>'
            f'<p class="lede">{len(held)} figures and {points} dated points, each with the page and the sentence that states it. You asked for: {esc(r["text"])}.</p>' + looked
            + (f'<h2>What the record says</h2><p>{esc(r["analysis"])}</p>' if r.get("analysis") else f'<h2>What the record says</h2><p>{esc(" ".join(says))}</p>' if says else "")
            + f'<h2>The figures</h2><div class="card" style="overflow-x:auto"><table class="pts"><tr><th>Figure</th><th>Latest</th><th>As of</th><th>Points</th><th>History</th><th>File</th></tr>{trs}</table></div>'
            + (f'<h2>What could not be verified</h2><p>{esc(state["note"])}</p>' if state.get("note") else "")
            + ('<h2>Continue this research</h2><div class="card"><form onsubmit="return more(event)"><input name="text" maxlength="300" required '
               f'placeholder="Add revenue by year — go back to the first round — only post-money valuations" style="width:100%;font:16px var(--display);padding:11px 13px;border-radius:9px;border:1px solid var(--line)">'
               '<div class="cta" style="margin-top:12px"><button class="btn" style="border:0;cursor:pointer;font:600 15px var(--display)">Continue</button>'
               '<span class="meta" style="align-self:center;margin:0">Pro: the researcher picks up where it stopped and follows your direction.</span></div><p class="meta" id="mm"></p></form></div>'
               '<script>async function more(e){e.preventDefault();const m=document.getElementById("mm");m.textContent="Sending…";'
               'const r=await fetch("/api/request/"+location.pathname.split("/").pop()+"/more",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({text:e.target.text.value})});'
               'const d=await r.json().catch(()=>({}));if(r.ok&&d.path){location.href=d.path}else if(r.status==401||r.status==402){m.innerHTML=(d.detail||"")+\' <a href="/app">See Tally Pro</a>\'}'
               'else{m.textContent=d.detail||"That did not go through."}return false}</script>')
            + f'<div class="share"><a href="{sub}">Open the page of {esc(name)}</a><a href="{sub}.json">All figures as JSON</a>'
              f'<button type="button" data-copy="{SITE}/request/{esc(r["token"])}">Copy the link to this page</button></div>'
            + f'<p class="meta">Researched {esc((r.get("done_at") or r.get("created_at") or "")[:10])}. The figures stay on record and are read again as they change. Every value opens to its source.</p>'
            '<div class="cta"><a class="btn ghost" href="/">Search another</a></div>')
    return shell(f"{name}: the numbers on record | Tally", f"{len(held)} figures and {points} dated points about {name}, each with its source.", f"/request/{r['token']}", body).replace(
        '<meta name="twitter:card"', '<meta name="robots" content="noindex"><meta name="twitter:card"', 1)


def coverage_page(sets):
    """What the record covers: each kind of subject, the figures each should carry, and what is on record today."""
    import coverage
    subjects = sum(len(rows) for _, _, _, rows, _ in sets)
    desc = "; ".join(f"{len(rows)} {name[0].lower() + name[1:]} ({share:.0%} of their standard figures on record)" for name, _, _, rows, share in sets)
    body = ('<h1 style="margin-top:22px">What Tally covers</h1>'
            f'<p class="lede">Tally keeps a fixed set of figures for each subject it follows: {esc(desc)}. A dot is a figure on record with its source and history; an empty cell is one Tally does not have yet.</p>')
    for name, key, figures, rows, share in sets:
        full = sum(1 for _, cs in rows if all(c and c["_has"] for c in cs))
        head = "".join(f"<th>{esc(coverage.label(f))}</th>" for f in figures)
        trs = ""
        for who, cs in rows:
            tds = "".join(f'<td style="font-weight:400">' + (f'<a href="{number_path(c)}" title="{esc(c["title"])}" style="text-decoration:none;color:#0a8f5b">●</a>' if c and c["_has"]
                          else '<span style="color:#98a2b3" title="tracked, no value yet">○</span>' if c else '<span style="color:#c9ced8" title="not tracked yet">·</span>') + "</td>" for c in cs)
            trs += f'<tr><td style="font:15px var(--display);color:var(--ink)"><a href="{subject_path(who)}">{esc(who)}</a></td>{tds}</tr>'
        body += (f'<h2 id="{key}">{esc(name)}</h2><p class="q">{len(rows)} followed · {share:.0%} of the standard figures on record · {full} complete</p>'
                 f'<div class="card" style="overflow-x:auto"><table class="pts"><tr><th></th>{head}</tr>{trs}</table></div>')
    body += ('<h2>How a company gets on the list</h2><p>A private company is followed when it meets one of three tests: a latest valuation of at least $1 billion or at least $100 million raised; '
             'a place on a published list of leading AI or cloud companies; or people asking Tally for its numbers. The list is reviewed monthly. '
             'A company that is acquired, lists its shares or closes stops being read, and its history stays on record.</p>'
             '<p class="q">● on record · ○ tracked, no value yet · · not tracked yet. Missing a company or a figure? Type it in the <a href="/">search box</a>: what is not on record is researched while you watch.</p>')
    return shell("What Tally covers: companies, figures and gaps | Tally", f"{subjects} subjects followed: {desc}. Every figure with its source and history."[:300], "/coverage", body,
                 ld_json(crumbs(("Coverage", "/coverage"))))


def findings_page(rows, stars=(), valuations=(), revenue=()):
    """Findings: short pages built from the record, each one a question the history answers."""
    body = ('<h1 style="margin-top:22px">Findings</h1><p class="q">What the record shows when its numbers are put side by side. Each finding is rebuilt from the data every day, and every figure opens to its history and source.</p>'
            f'<a class="card" style="display:block;text-decoration:none;margin:14px 0" href="/findings/ai-hiring"><b style="font-size:18px">Who is hiring fastest in AI: open roles now and a year ago</b>'
            f'<p class="q" style="margin:6px 0 0">{esc(_hiring_lede(rows))}</p></a>'
            f'<a class="card" style="display:block;text-decoration:none;margin:14px 0" href="/findings/open-source-stars"><b style="font-size:18px">The fastest-growing open-source AI and developer projects, by GitHub stars</b>'
            f'<p class="q" style="margin:6px 0 0">{esc(_stars_lede(stars))}</p></a>'
            f'<a class="card" style="display:block;text-decoration:none;margin:14px 0" href="/findings/ai-valuations"><b style="font-size:18px">How far private AI and software valuations moved in a year</b>'
            f'<p class="q" style="margin:6px 0 0">{esc(_valuations_lede(valuations))}</p></a>'
            f'<a class="card" style="display:block;text-decoration:none;margin:14px 0" href="/findings/ai-revenue"><b style="font-size:18px">AI companies\' revenue run-rates: first and latest on record</b>'
            f'<p class="q" style="margin:6px 0 0">{esc(_revenue_lede(revenue))}</p></a>')
    return shell("Findings from the record | Tally", "Short, sourced findings built from Tally's history of company numbers: hiring, funding, prices and open-source traction.", "/findings", body)


_GROWTH_ORDER = ("numbers", "values", "subjects", "clicks", "impressions", "visitors", "views", "crawls", "google")


def growth_page(items):
    """Tally's own growth, in the open. items: [(metric, points)], each one of the numbers under free|tally."""
    def one(m, pts):
        txt, unit = fmt(pts[-1]["value"], m["unit"]) if pts else ("no value yet", "")
        daily = "daily" in m["title"]
        return (f'<div class="card" style="margin:14px 0"><h2 style="margin:0 0 2px"><a href="{number_path(m)}">{esc((lambda x: x[:1].upper() + x[1:])(m["title"].split(" · ", 1)[-1]))}</a></h2>'
                f'<div style="font-size:30px;font-weight:700;letter-spacing:-.03em">{esc(txt)} <small style="font:12px var(--mono);color:var(--mute)">{esc(unit)}{" on " + when(pts[-1]["at"]) if daily and pts else ""}</small></div>'
                f'{chart(pts, m["unit"], h=200, bars=daily) if len(pts) >= 2 else ""}'
                f'<p class="q" style="margin:6px 0 0">{esc(m["question"])} <a href="{number_path(m)}">History and data</a></p></div>')
    body = ('<h1 style="margin-top:22px">Tally\'s growth, in the open</h1>'
            '<p class="lede">Tally keeps the history of other companies\' numbers. These are its own: what the record holds and who comes to read it, updated once a day and kept the same way as every other number here.</p>'
            + "".join(one(m, pts) for m, pts in sorted(items, key=lambda x: (_GROWTH_ORDER.index(x[0]["skill"].split("|")[-1]) if x[0]["skill"].split("|")[-1] in _GROWTH_ORDER else 99, x[0]["id"]))) +
            '<p class="q">How these are counted: the site counts page views and distinct visitors itself, with no cookies and without storing addresses. Crawlers that name themselves are counted apart; '
            'some that do not are in the visitor figures, and many of those name Google as where they came from. The clicks and impressions are therefore taken from Google Search Console, which reports each day about two days late: '
            'they are the cleanest sign of real readers. Days are UTC. What visitors searched for is not published.</p>')
    return shell("Tally's growth, in the open: numbers tracked, visitors, crawler reads | Tally",
                 "Tally's own figures with their history: numbers and dated values on record, daily visitors, clicks and impressions in Google Search, and pages read by search and AI crawlers.", "/growth", body)


def corrections_page(rows):
    """The public log of what was taken out of the record or changed in it, and why."""
    items = "".join(f'<tr><td style="white-space:nowrap"><time datetime="{esc(r["at"][:10])}">{esc(when(r["at"]) or r["at"][:10])}</time></td><td><b>{esc(r["title"] or "")}</b><br>{esc(r["what"] or "")}</td>'
                    f'<td style="color:#667085">{esc(r["why"] or "")}</td></tr>' for r in rows)
    body = ('<h1 style="margin-top:22px">Corrections and removals</h1><p class="q">Every value Tally has taken out of the record or changed after publishing it, with the reason. '
            'A record that shows its own edits can be checked; one that rewrites itself quietly cannot.</p>'
            '<div class="card"><b>Found a wrong value, a wrong source, or something that should not be here?</b><p style="margin:6px 0 0">Open an issue at '
            '<a href="https://github.com/verkyyi/tally/issues" rel="noopener">github.com/verkyyi/tally/issues</a> with the address of the number and what is wrong. '
            'Reports are answered within five working days, and a value that cannot be supported by its source is removed.</p></div>'
            + (f'<h2>The log</h2><div style="overflow-x:auto"><table class="pts"><tr><th>When</th><th>What</th><th>Why</th></tr>{items}</table></div>' if rows else '<p class="q">Nothing has been removed or changed yet.</p>'))
    return shell("Corrections and removals | Tally", "The public log of values Tally removed or changed after publishing them, with the reason for each, and how to report a wrong value.", "/corrections", body)


def number_data(m, t, pts):
    """A number as data, for other sites, scripts and agents: its value, where it came from, and its whole history with a source per point."""
    url = SITE + number_path(m)
    last = pts[-1] if pts else {}
    return {"id": m["id"], "title": m["title"], "question": m["question"], "unit": m.get("unit") or "", "value": t["value"],
            "as_of": (t.get("as_of") or last.get("at") or "")[:10] or None, "source": last.get("url") or m.get("source_url"),
            "page": url, "recipe": f"{SITE}/n/{m['id']}/recipe", "csv": f"{SITE}/n/{m['id']}/history.csv", "chart_image": f"{SITE}/n/{m['id']}/chart.svg",
            "license": "CC BY 4.0", "license_url": LICENSE_URL, "license_scope": LICENSE_SCOPE, "attribution": f"Tally, {url}",
            **publication.status(m["id"]),
            "history": [{"date": p["at"][:10], "value": p["value"], "kind": KINDS.get(p["origin"], "read by Tally"), "source": p.get("url") or (m.get("source_url") if p["origin"] != "source_history" else None)}
                        | ({"label": p["label"]} if p.get("label") else {}) for p in pts]}


def citation(m, t, pts):
    """One sentence a person can paste into a report: the value, its date, the original source, and where the record is kept."""
    txt, unit = fmt(t["value"], t["unit"])
    src = (pts[-1].get("url") if pts else None) or m.get("source_url") or ""
    host = re.sub(r"^www\.", "", src.split("/")[2]) if src.count("/") >= 2 else ""
    asof = when(t.get("as_of") or t.get("last_checked")) or ""
    return tr("{title}: {value}{asof}.{source} via Tally, {url}", title=i18n.title(m["title"]), value=f'{txt}{" " + unit if unit else ""}', asof=tr(", as of {date}", date=asof) if asof else "",
              source=tr(" Source: {host},", host=host) if host else "", url=SITE + i18n.prefixed(number_path(m)))


def number_text(m, t, pts):
    """The number as plain text (Markdown), for an agent that reads pages rather than JSON."""
    txt, unit = fmt(t["value"], t["unit"])
    if publication.pending(m["id"]):
        return f'# {m["title"]}\n\n**Pending verification**\n\n{publication.PENDING[m["id"]]["reason"]} Original records are retained; no current value or comparison is published.\n'
    rows = "\n".join(f'| {p["at"][:10]} | {p["value"]:.12g} | {KINDS.get(p["origin"], "read by Tally")} | {p.get("url") or ""} |' for p in pts[-200:])
    return (f'# {m["title"]}\n\n{m["question"]}\n\n**{txt or "no value yet"}{" " + unit if unit and txt else ""}**'
            f'{", as of " + (when(t.get("as_of") or t.get("last_checked")) or "") if txt else ""}\n\n'
            f'Cite as: {citation(m, t, pts) if txt else "no value yet"}\n\nLicense: CC BY 4.0 ({LICENSE_URL}). Page: {SITE}{number_path(m)}\n'
            f'JSON: {SITE}/n/{m["id"]}.json · CSV: {SITE}/n/{m["id"]}/history.csv · How it is obtained: {SITE}/n/{m["id"]}/recipe\n\n'
            f'## History ({len(pts)} points{", last 200 shown" if len(pts) > 200 else ""})\n\n| date | value | kind | source |\n|---|---|---|---|\n{rows}\n')


def badge_svg(m, t):
    """A small two-part badge for a README: what the number is, and its value. It links nowhere by itself: the snippet wraps it in a link."""
    txt, unit = fmt(t.get("value"), t.get("unit"))
    left = m["title"].split(" · ", 1)[-1] + " history"
    right = (txt or "no value yet") + (f" {unit}" if unit and txt and len(unit) <= 10 and unit.lower() not in left.lower() else "")
    wl, wr = 12 + int(len(left) * 6.2), 12 + int(len(right) * 6.6)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{wl + wr}" height="20" role="img" aria-label="{esc(m["title"])}: {esc(right)}"><title>{esc(m["title"])}: {esc(right)} (Tally)</title>'
            f'<clipPath id="r"><rect width="{wl + wr}" height="20" rx="4"/></clipPath><g clip-path="url(#r)"><rect width="{wl}" height="20" fill="#3b4252"/><rect x="{wl}" width="{wr}" height="20" fill="#2f5bff"/></g>'
            f'<g fill="#fff" font-family="Verdana,DejaVu Sans,sans-serif" font-size="11" text-anchor="middle"><text x="{wl / 2:.0f}" y="14">{esc(left)}</text><text x="{wl + wr / 2:.0f}" y="14" font-weight="bold">{esc(right)}</text></g></svg>')


DATASET_DOI = "10.5281/zenodo.24429662"  # every version of the weekly snapshot (github.com/verkyyi/tally-data)


def bibtex(m, t):
    key = re.sub(r"[^a-z0-9]+", "_", m["title"].lower()).strip("_")
    return (f'@misc{{tally_{key},\n  title = {{{m["title"]}}},\n  author = {{{{Tally}}}},\n  year = {{{datetime.now(timezone.utc).year}}},\n'
            f'  howpublished = {{\\url{{{SITE}{number_path(m)}}}}},\n  note = {{Accessed {datetime.now(timezone.utc).strftime("%Y-%m-%d")}; history with a source for each value}}\n}}')


def use_box(m, t, pts):
    """How to quote, download, link or embed this number."""
    if t["value"] is None:
        return ""
    url, mid = SITE + number_path(m), m["id"]
    cite = citation(m, t, pts)
    return (f'<h2>{esc(tr("Cite or use this number"))}</h2><div class="card usebox"><p class="meta" style="margin:0 0 6px">{esc(tr("Paste into a report or a post"))}</p>'
            f'<pre id="cite">{esc(cite)}</pre><div class="share" style="margin-top:0"><button type="button" data-copy="{esc(cite)}">{esc(tr("Copy citation"))}</button>'
            f'<a href="/n/{mid}.json">JSON</a><a href="/n/{mid}/history.csv">CSV</a><a href="/n/{mid}.md">{esc(tr("Plain text"))}</a><a href="/n/{mid}/chart.svg">{esc(tr("Chart image"))}</a></div>'
            f'<p class="meta" style="margin:14px 0 6px">{esc(tr("A live card for a website (it updates by itself)"))}</p>'
            f'<pre>&lt;iframe src="{SITE}/embed/n/{mid}" width="600" height="270" style="border:0" loading="lazy" title="{esc(m["title"])}"&gt;&lt;/iframe&gt;</pre>'
            f'<p class="meta" style="margin:14px 0 6px">{esc(tr("A badge for a README (it updates by itself):"))} <img src="/badge/n/{mid}.svg" alt="" height="20" style="vertical-align:middle"></p>'
            f'<pre>[![{esc(m["title"])} history]({SITE}/badge/n/{mid}.svg)]({url})</pre>'
            f'<details style="margin-top:10px"><summary class="meta" style="cursor:pointer">BibTeX</summary><pre>{esc(bibtex(m, t))}</pre></details>'
            f'<p class="meta" style="margin:10px 0 0">{tr("Citing the whole record: Tally, {name}, {doi} (a dated snapshot is archived at Zenodo every week).", name="<i>Company and open-source numbers with history and sources</i>", doi=f"""<a href="https://doi.org/{DATASET_DOI}" rel="noopener">doi:{DATASET_DOI}</a>""")}</p>'
            f'<p class="meta" style="margin:10px 0 0">{tr("Free to use with a link back to this page ({cc}). Each past value links to the page it was read from.", cc=f"""<a href="{LICENSE_URL}" rel="license noopener">CC BY 4.0</a>""")}</p></div>')


def embed_page(m, t, pts):
    """The live card on its own page, to sit inside an iframe on someone else's site."""
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{esc(m["title"])} | Tally</title>'
            f'<meta name="robots" content="noindex"><link rel="canonical" href="{SITE}{number_path(m)}"><style>html,body{{margin:0;background:transparent}}a{{display:block}}svg{{width:100%;height:auto;display:block}}</style></head>'
            f'<body><a href="{SITE}{number_path(m)}" target="_blank" rel="noopener" aria-label="{esc(m["title"])} on Tally">{card_svg(m, t, pts)}</a></body></html>')


def share_bar(path, text):
    """Ways to pass a page on: copy its link, or open a post about it on X or LinkedIn with the link filled in."""
    from urllib.parse import quote
    url = SITE + path
    url = SITE + i18n.prefixed(path) if i18n.translated(path) else url  # the page in the reader's language
    return (f'<div class="share"><button type="button" data-copy="{esc(url)}">{esc(tr("Copy link"))}</button>'
            f'<a href="https://twitter.com/intent/tweet?text={quote(text)}&url={quote(url, safe="")}" target="_blank" rel="noopener">{esc(tr("Post on X"))}</a>'
            f'<a href="https://www.linkedin.com/sharing/share-offsite/?url={quote(url, safe="")}" target="_blank" rel="noopener">{esc(tr("Share on LinkedIn"))}</a></div>')


def nav_links():
    """The header's links, in the page's language."""
    a = lambda href, label, bold=False: f'<a href="{href}" style="text-decoration:none{";font-weight:600" if bold else ""}">{esc(label)}</a>'
    return "".join(a(h, tr(label)) for h, label in (("/companies", "Companies"), ("/countries", "Countries"), ("/states", "US states"), ("/projects", "Projects"),
                                                     ("/models", "AI models"), ("/numbers", "All numbers"))) + a("/app", tr("Your board"), True)


def footer():
    links = " · ".join(f'<a href="{h}">{esc(tr(label))}</a>' for h, label in (
        ("/numbers", "All numbers"), ("/companies", "Companies"), ("/countries", "Countries"), ("/states", "US states"), ("/projects", "Projects"), ("/models", "AI models"),
        ("/top", "Rankings"), ("/this-week", "This week"), ("/changes", "What changed"), ("/findings", "Findings"), ("/coverage", "Coverage"), ("/corrections", "Corrections"),
        ("/agents", "For AI agents"), ("/growth", "Growth"), ("/privacy", "Privacy"), ("/terms", "Terms")))
    said = tr('The record is free to use with a link back ({cc}, for the compilation Tally makes: {covers}); every number has a JSON and a CSV address, see {llms}, or take the whole record from the {dataset}. '
              'Tally keeps a running tally of the outside world. Every number shows its evidence; when a value is not on the page, Tally says "no value yet".',
              cc='<a href="https://creativecommons.org/licenses/by/4.0/" rel="license noopener">CC BY 4.0</a>', covers=f'<a href="/terms#data">{esc(tr("what that covers"))}</a>',
              llms='<a href="/llms.txt">llms.txt</a>', dataset=f'<a href="https://github.com/verkyyi/tally-data" rel="noopener">{esc(tr("open dataset"))}</a>')
    units = f' <span class="units">{esc(tr("Values keep their short form in every language: K thousand, M million, B billion (10^9), T trillion (10^12)."))}</span>' if i18n.lang() != i18n.DEFAULT else ""
    return f'<footer>{said}{units} ·\n{links}</footer>'


def shell(title, desc, path, body, ld=None, image="/static/img/board.png"):
    """A whole page. path is the English address; in another language the page is served, canonical and linked under that
    language's prefix, with every language version named as an alternate (i18n.py)."""
    code = i18n.lang()
    meta = i18n.META[code]
    canon = SITE + i18n.prefixed(path)
    out = f"""<!doctype html><html lang="{meta["html_lang"]}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title><meta name="description" content="{esc(desc)}"><link rel="canonical" href="{esc(canon)}">{i18n.alternates(path)}
<link rel="icon" href="/static/img/logo.svg?v=3" type="image/svg+xml"><link rel="icon" type="image/png" sizes="32x32" href="/static/img/favicon-32.png?v=3"><link rel="apple-touch-icon" href="/static/img/favicon-180.png?v=3">
<meta property="og:title" content="{esc(title)}"><meta property="og:description" content="{esc(desc)}"><meta property="og:type" content="website"><meta property="og:locale" content="{meta["og_locale"]}">
<meta property="og:url" content="{esc(canon)}"><meta property="og:image" content="{SITE}{esc(image)}"><meta property="og:image:width" content="1200"><meta property="og:image:height" content="630"><meta name="twitter:card" content="summary_large_image">
{f'<script type="application/ld+json">{ld}</script>' if ld else ''}<style>{CSS}</style></head><body><div class="wrap">
<header style="gap:14px;flex-wrap:wrap"><a class="brand" href="/"><img src="/static/img/logo.svg" alt="" width="30" height="30">Tally</a>
<div class="sbox"><input type="search" data-suggest autocomplete="off" placeholder="{esc(tr("Search a number"))}" aria-label="{esc(tr("Search a number"))}"></div>
<nav style="display:flex;gap:16px;flex-wrap:wrap;justify-content:flex-end;align-items:center;font-size:15px">{nav_links()}<!--LANGS--></nav></header>
{body}
{i18n.js()}<script src="/static/pub.js?v=17" defer></script>
{footer()}</div></body></html>"""
    return i18n.localize(out).replace("<!--LANGS-->", i18n.switcher(path), 1)


_PATHS = {"at": 0.0, "by_id": {}, "by_path": {}}
_paths_lock = threading.Lock()


def paths(force=False):
    """Every number's page address, both ways: /c/<whose it is>/<what it measures>, for example /c/microsoft/quarterly-net-income.
    When two numbers would share an address, the newer one's ends with its id. Each address is also written down, so that
    after a title changes the old address can still lead to the page. Worked out again at most once a minute."""
    import time
    stale = force or _PATHS.get("key") != db.catalog_sig()  # built again when the numbers change, not every minute
    if stale and _PATHS["by_id"] and not force and not _paths_lock.acquire(blocking=False):
        return _PATHS  # another thread is rebuilding: the last copy will do
    elif stale and (force or not _PATHS["by_id"]):
        _paths_lock.acquire()
    if not stale:
        return _PATHS
    try:
        if not force and _PATHS.get("key") == db.catalog_sig():
            return _PATHS
        by_id, by_path = {}, {}
        for m in db.q("SELECT id, title, company FROM metrics ORDER BY id"):
            sub, title = subject(m), m["title"] or ""
            p = f'/c/{slug(sub)}/{slug(title[len(sub) + 3:] if title.startswith(sub + " · ") else title)}'
            if p in by_path:
                p += f'-{m["id"]}'
            by_id[m["id"]], by_path[p] = p, m["id"]
        kept = {r["path"]: r["metric_id"] for r in db.q("SELECT path, metric_id FROM paths")}
        new = [(p, i) for p, i in by_path.items() if kept.get(p) != i]
        if new:  # one transaction: after an import of 30,000 numbers, one write each held the first page for half a minute
            db.run_many("INSERT OR REPLACE INTO paths(path, metric_id) VALUES(?,?)", new)
        _PATHS.update(at=time.time(), by_id=by_id, by_path=by_path, key=db.catalog_sig())
    finally:
        _paths_lock.release()
    return _PATHS


def number_path(m):
    """The address of a number's page. /n/<id> is the fallback, and always redirects to the page."""
    return paths()["by_id"].get(m["id"]) or paths(True)["by_id"].get(m["id"]) or f"/n/{m['id']}"


def subject_path(name):
    return f"/c/{slug(name)}"


def _utc(iso):
    try:
        return datetime.strptime((iso or "")[:19].replace(" ", "T").rstrip("Z"), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        try:
            return datetime.strptime((iso or "")[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            return None


def move_chip(pts, unit):
    """The last time the value moved, as a small label beside it: which way, by how much, and when. Empty when it never moved."""
    pts = [p for p in pts or [] if p.get("value") is not None]
    for i in range(len(pts) - 1, 0, -1):
        new, old = pts[i]["value"], pts[i - 1]["value"]
        if new == old:
            continue
        if seam(pts[i - 1], pts[i]):
            return ""
        d, at, now = new - old, _utc(pts[i].get("at") or pts[i].get("as_of")), datetime.now(timezone.utc)
        pct = abs(d) / abs(old) * 100 if old else 0
        size = fmt(abs(d), unit)[0] if pct < 1 else f"{pct:.1f}%" if pct < 10 else f"{pct:,.0f}%"
        days = (now.date() - at.date()).days if at else None
        on = "" if at is None else tr("today") if days <= 0 else tr("yesterday") if days == 1 else i18n.date(at, "md") if at.year == now.year else i18n.date(at, "mon")
        return f'<span class="chip {"up" if d > 0 else "down"}">{"▲" if d > 0 else "▼"} {esc(size)}{" · " + on if on else ""}</span>'
    return ""


def seam(a, b):
    """True where a number's past, taken from its source's records, meets Tally's own first reading more than eight days
    later. A difference across that gap cannot be dated (and is often two sources disagreeing), so it is never reported
    as a change. A source that keeps daily or weekly records leaves no such gap."""
    if a.get("origin") != "source_history" or b.get("origin") == "source_history":
        return False
    x, y = _utc(a.get("at") or a.get("as_of")), _utc(b.get("at") or b.get("as_of"))
    return x is None or y is None or (y - x).days > 8


def last_move(pts):
    """The last two readings that differ: (earlier point, later point), or None when the value never moved or the only
    difference is a seam."""
    pts = [p for p in pts or [] if p.get("value") is not None]
    mv = next(((pts[i - 1], pts[i]) for i in range(len(pts) - 1, 0, -1) if pts[i]["value"] != pts[i - 1]["value"]), None)
    return None if mv and seam(*mv) else mv


def fresh(checked, failures=0, every=None):
    """How current a number is, for the foot of its card: a dot and a few words. Green when it was read on schedule,
    amber when a read is overdue, grey when the source could not be read on the last few tries."""
    at, now = _utc(checked), datetime.now(timezone.utc)
    if (failures or 0) >= 2:
        return f'<span><span class="dot off"></span>{esc(tr("not readable for {n} days", n=failures))}</span>'
    if at is None:
        return f'<span><span class="dot off"></span>{esc(tr("not read yet"))}</span>'
    h = (now - at).total_seconds() / 3600
    ago = tr("just now") if h < 1 else tr("{n}h ago", n=int(h)) if h < 24 else tr("yesterday") if h < 48 else tr("{n}d ago", n=int(h // 24))
    due = {"week": 7, "month": 30}.get(every, 1) * 24
    return f'<span><span class="dot {"ok" if h <= due * 2 + 12 else "late"}"></span>{esc(tr("read {ago}", ago=ago))}</span>'


def tile_link(t):
    txt, unit = fmt(t["value"], t["unit"])
    v = f'<div class="v">{esc(txt)}<small>{esc(unit)}</small>{move_chip(t.get("spark"), t["unit"])}</div>' if txt else f'<div class="v" style="font-size:16px;color:#667085;font-weight:500">{esc(tr(t.get("publication_label", "no value yet")))}</div>'
    return f'<a class="t" href="{number_path(t)}"><b>{esc(i18n.title(t["title"]))}</b>{v}<div class="m">{fresh(t.get("last_checked"), t.get("read_failures"), t.get("every"))}<span>{"" if t["live"] else esc(tr("delayed · "))}{esc(tr("tracked by {n}", n=t["followers"]))}</span></div></a>'


def _thin(pts, n=420):
    """Keep a long series drawable: every k-th point, always with the last one."""
    if len(pts) <= n:
        return pts
    k = len(pts) // n + 1
    return pts[::k] + ([pts[-1]] if (len(pts) - 1) % k else [])


C2 = "#e8590c"  # the second series in a comparison


def _scale(vs):
    lo, hi = min(vs), max(vs)
    lo = 0 if lo >= 0 and lo < hi * 0.6 else lo  # start at zero unless the series sits far above it
    return lo, (hi if hi > lo else lo + 1)


def _line(ts, vs, X, Y, step):
    """An SVG path through the points. step: the value holds until the next point (funding rounds), instead of sloping to it."""
    d = ""
    for i, (t, v) in enumerate(zip(ts, vs)):
        d += f"M{X(t):.1f} {Y(v):.1f}" if not i else (f" H{X(t):.1f} V{Y(v):.1f}" if step else f" L{X(t):.1f} {Y(v):.1f}")
    return d


VAGUE_LABELS = {"private", "round", "funding round", "venture round", "funding", "update", "unknown", "other", "n/a", "undisclosed", "price change"}


def _short(label, n=30):
    """A label cut to fit beside a chart line: whole words, then an ellipsis. The full text is in the table and on hover."""
    label = re.sub(r"\s*\(.*$", "", label).strip() or label  # a bracketed aside is the first thing to go
    if len(label) <= n:
        return label
    return label[:n].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def _events(pts, limit=5):
    """The steps worth naming on a chart: points where the value changed and whose event has a name. The latest one always,
    then the largest moves in value, at most `limit`, so a long history stays readable. Returns indexes into pts."""
    clear = lambda p: bool(p.get("label")) and p["label"].strip().lower() not in VAGUE_LABELS and not p["label"].lower().startswith(("archived", "as of "))
    named = [i for i in range(1, len(pts)) if pts[i]["value"] != pts[i - 1]["value"] and clear(pts[i])]
    if pts and clear(pts[0]):
        named.insert(0, 0)
    if len(named) <= limit:
        return named
    size = lambda i: abs(pts[i]["value"] - pts[i - 1]["value"]) if i else 0  # the moves that are large on the chart, not large in percent
    keep = {named[-1]} | set(sorted(named[:-1], key=size, reverse=True)[:limit - 1])
    return sorted(keep)


def chart(pts, unit, w=820, h=280, card=False, versions=(), step=False, other=None, bars=False, events=False):
    """A real chart: area and line over time, three value gridlines, year marks. pts: [{at, value, origin}], oldest first.
    other: (pts, unit, step) draws a second series; it shares the value axis when the units match, else it gets its own on the right.
    events: name the steps whose event is known (a round, a price change) beside the line."""
    from datetime import datetime as _dt
    stamp = lambda ps: [_dt.strptime(p["at"][:10], "%Y-%m-%d").timestamp() for p in ps]
    every = [p for p in pts if p.get("value") is not None]  # all of them: the chart can be asked for the value at any moment
    pts = _thin(every)
    if len(pts) < 2:
        return ""
    ts, vs = stamp(pts), [p["value"] for p in pts]
    ts2 = vs2 = None
    if other:
        p2 = _thin([p for p in other[0] if p.get("value") is not None])
        if len(p2) >= 2:
            ts2, vs2 = stamp(p2), [p["value"] for p in p2]
    shared = vs2 is not None and (other[1] or "") == (unit or "")
    own = vs2 is not None and not shared
    t0, t1 = min(ts[0], ts2[0]) if vs2 else ts[0], max(ts[-1], ts2[-1]) if vs2 else ts[-1]
    t1 = t1 if t1 > t0 else t0 + 1
    lo, hi = _scale(vs + vs2 if shared else vs)
    L, R, T, B = (8, 8, 10, 22) if card else (58, 58 if own else 14, 14, 30)
    X = lambda t: L + (t - t0) / (t1 - t0) * (w - L - R)
    Y = lambda v: T + (1 - (v - lo) / (hi - lo)) * (h - T - B)
    if bars and not vs2:  # one bar per period: a month's total is not a level that carries on to the next month
        lo, bw = min(lo, 0), max(6.0, min(46.0, (w - L - R) / len(ts) * 0.62))
        L, R = L + bw / 2, R + bw / 2
        where = {t: L + i / (len(ts) - 1) * (w - L - R) for i, t in enumerate(ts)}  # periods sit evenly, whatever day each was read
        X = lambda t: where[t]
        rects = "".join(f'<rect x="{X(t) - bw / 2:.1f}" y="{Y(v):.1f}" width="{bw:.1f}" height="{max(h - B - Y(v), 1):.1f}" rx="3" fill="#2f5bff" fill-opacity="{1 if i == len(ts) - 1 else .45}"/>'
                        for i, (t, v) in enumerate(zip(ts, vs)))
        labels = "".join(f'<text x="{X(t):.1f}" y="{h - B + 16}" text-anchor="middle" font-size="11" fill="#667085">{i18n.date(_dt.fromtimestamp(t), "b")}</text>' for t in ts) if len(ts) <= 14 else ""
        grid = "" if card else "".join(f'<line x1="{L - bw / 2}" x2="{w - R + bw / 2}" y1="{Y(lo + (hi - lo) * f):.1f}" y2="{Y(lo + (hi - lo) * f):.1f}" stroke="#e1e4ea"/>'
                                         f'<text x="{L - bw / 2 - 8}" y="{Y(lo + (hi - lo) * f) + 4:.1f}" text-anchor="end" font-size="11" fill="#667085">{esc(fmt(lo + (hi - lo) * f, unit)[0])}</text>' for f in (0, .5, 1))
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" aria-label="{esc(tr("History chart"))}" font-family="-apple-system,Segoe UI,Helvetica,Arial,sans-serif" '
                f'style="width:100%;height:auto;display:block">{grid}{rects}{labels}</svg>')
    line = _line(ts, vs, X, Y, step)
    area = line + f" L{X(ts[-1]):.1f} {h - B} L{X(ts[0]):.1f} {h - B} Z"
    grid = ""
    if not card:
        for f in (0, .5, 1):
            v = lo + (hi - lo) * f
            grid += (f'<line x1="{L}" x2="{w - R}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="#e1e4ea"/>'
                     f'<text x="{L - 8}" y="{Y(v) + 4:.1f}" text-anchor="end" font-size="11" fill="{"#2f5bff" if own else "#667085"}">{esc(fmt(v, unit)[0])}</text>')
    second = ""
    if vs2:
        lo2, hi2 = (lo, hi) if shared else _scale(vs2)
        Y2 = lambda v: T + (1 - (v - lo2) / (hi2 - lo2)) * (h - T - B)
        second = (f'<path d="{_line(ts2, vs2, X, Y2, other[2])}" fill="none" stroke="{C2}" stroke-width="2" stroke-linejoin="round"/>'
                  f'<circle cx="{X(ts2[-1]):.1f}" cy="{Y2(vs2[-1]):.1f}" r="4" fill="{C2}"/>')
        if own and not card:
            for f in (0, .5, 1):
                v = lo2 + (hi2 - lo2) * f
                second += f'<text x="{w - R + 8}" y="{Y2(v) + 4:.1f}" font-size="11" fill="{C2}">{esc(fmt(v, other[1])[0])}</text>'
    y0, y1 = _dt.fromtimestamp(t0).year, _dt.fromtimestamp(t1).year
    marks = ""
    stride = max(1, (y1 - y0) // 6 + (1 if (y1 - y0) % 6 else 0)) if y1 > y0 else 1
    for y in range(y0 + 1, y1 + 1, stride):
        x = X(_dt(y, 1, 1).timestamp())
        if L <= x <= w - R:
            marks += f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{T}" y2="{h - B}" stroke="#eef0f4"/><text x="{x:.1f}" y="{h - B + 16}" text-anchor="middle" font-size="11" fill="#667085">{y}</text>'
    if y1 == y0:
        marks = (f'<text x="{L}" y="{h - B + 16}" font-size="11" fill="#667085">{i18n.date(_dt.fromtimestamp(t0), "short")}</text>'
                 f'<text x="{w - R}" y="{h - B + 16}" text-anchor="end" font-size="11" fill="#667085">{i18n.date(_dt.fromtimestamp(t1), "short")}</text>')
    for at, label in versions:  # a change of method is drawn on the line, so a step in the series can be read for what it is
        try:
            x = X(_dt.strptime(at[:10], "%Y-%m-%d").timestamp())
        except ValueError:
            continue
        if L <= x <= w - R:
            marks += (f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{T}" y2="{h - B}" stroke="#d92d20" stroke-dasharray="3 3"/>'
                      f'<text x="{x - 4:.1f}" y="{T + 10}" text-anchor="end" font-size="10" fill="#d92d20">{esc(label)}</text>')
    named = ""
    if events and not card and not vs2:
        placed = []  # (x, y) of the labels already drawn: one that would sit on top of another is left to the table below
        for i in reversed(_events(pts)):
            x, y = X(ts[i]), Y(vs[i])
            right = x > w - R - 120
            down = i > 0 and vs[i] < vs[i - 1]
            below = y - 8 < T + 10 or (right and down)  # no room above, or the line it stepped down from runs just above
            tx, ty = (x - 7 if right else x + 7), (y + 16 if below else y - 8)
            tip = f'{pts[i]["label"]} · {" ".join(z for z in fmt(vs[i], unit) if z)} · {i18n.date(_dt.fromtimestamp(ts[i]), "mon")}'
            named += f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" fill="#fff" stroke="#2f5bff" stroke-width="2"><title>{esc(tip)}</title></circle>'
            if any(abs(tx - px) < 110 and abs(ty - py) < 20 for px, py in placed):
                continue
            placed.append((tx, ty))
            named += (f'<text x="{tx:.1f}" y="{ty:.1f}" text-anchor="{"end" if right else "start"}" font-size="11" font-weight="600" fill="#0e1320" '
                      f'stroke="#fff" stroke-width="3" paint-order="stroke">{esc(_short(pts[i]["label"]))}</text>')
    probe = ""
    if not card and not vs2:  # what the page's script needs to answer "what was it here": every point, and how time and value map onto the drawing
        import json as _json
        data = [[int(t), p["value"], " ".join(x for x in fmt(p["value"], unit) if x), (p.get("label") or "")[:60]] for t, p in zip(stamp(_thin(every, 1500)), _thin(every, 1500))]
        probe = (f' data-probe="{esc(_json.dumps(data, separators=(",", ":")))}" data-x0="{L}" data-x1="{w - R}" data-y0="{T}" data-y1="{h - B}" data-t0="{int(t0)}" data-t1="{int(t1)}" '
                 f'data-lo="{lo}" data-hi="{hi}" data-step="{1 if step else 0}" data-w="{w}" data-h="{h}"')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}"{probe} role="img" aria-label="{esc(tr("History chart"))}" font-family="-apple-system,Segoe UI,Helvetica,Arial,sans-serif" '
            f'style="width:100%;height:auto;display:block">{marks}{grid}<path d="{area}" fill="#2f5bff" fill-opacity="{".05" if vs2 else ".09"}"/>'
            f'<path d="{line}" fill="none" stroke="#2f5bff" stroke-width="2" stroke-linejoin="round"/><circle cx="{X(ts[-1]):.1f}" cy="{Y(vs[-1]):.1f}" r="4" fill="#2f5bff"/>{second}{named}</svg>')


def moved_page(cards, since, until):
    """What moved this week: the numbers whose value changed in the last seven days, biggest news first."""
    names = [plain_name(c["m"]) for c in cards[:3]]
    span = f'{since.strftime("%B %-d")} to {until.strftime("%B %-d, %Y")}'
    grid = "".join(landing_card(c["m"], c["t"], c["pts"], chip=c["chip"]) for c in cards)
    body = (f'<h1 style="margin-top:22px">What moved this week</h1><p class="q">{len(cards)} numbers on Tally changed between {esc(span)}. '
            'Funding rounds, valuations and prices come first, then the biggest moves. Each card opens the number\'s history and its source.</p>'
            + share_bar("/this-week", f'What moved this week on Tally: {", ".join(names)}' if names else "What moved this week on Tally")
            + (f'<div class="cards" style="margin-top:16px">{grid}</div>' if cards else '<p class="q">Nothing has moved in the last seven days.</p>')
            + '<div class="cta"><a class="btn ghost" href="/changes">Every change, day by day</a><a class="btn ghost" href="/feed.xml">Feed</a><a class="btn" href="/app?setup=1">Follow the numbers you care about</a></div>')
    title = next((x for x in (f'What moved this week: {", ".join(names[:k])} | Tally' for k in (3, 2, 1)) if len(x) <= 100), "What moved this week | Tally") if names else "What moved this week | Tally"
    return shell(title, f'Numbers that changed between {span}: {", ".join(plain_name(c["m"]) for c in cards[:6])}. Each with its history and its source.'[:300], "/this-week", body)


def landing_card(m, t, pts, rising=False, chip=None):
    """One number on the landing page: its value, its past, where it comes from. The whole card opens the number's page."""
    txt, unit = fmt(t["value"], t["unit"])
    svg = chart(pts, t["unit"], 300, 78, card=True, step=core.stepped(m), bars=core.by_period(m, pts)).replace(f'role="img" aria-label="{esc(tr("History chart"))}"', 'aria-hidden="true"')
    src = tr("archived pricing pages") if m["title"].lower().endswith("plan price") else tr("funding announcements") if core.round_kind(m) else (
        tr("its entries, each with a link") if m["kind"] == "count" else re.sub(r"^www\.", "", (m.get("source_url") or "").split("/")[2]) if (m.get("source_url") or "").count("/") >= 2 else tr("its source"))
    return (f'<a class="num" href="{number_path(m)}"><b>{esc(i18n.title(m["title"]))}{"<i>" + esc(tr("in the news")) + "</i>" if rising else ""}</b><div class="v">{esc(txt)}<small>{esc(unit)}</small>{chip if chip is not None else move_chip(pts, t["unit"])}</div>{svg}'
            f'<div class="m">{fresh(m.get("last_checked_at"), m.get("read_failures"), core.read_every(m))}<span>{esc(src)}</span></div></a>')


def landing_template(html):
    """The home page's fixed text (static/landing.html) in the page's language: each sentence of it is an entry of the
    catalog's "landing" part, replaced whole, before the cards (data) go in."""
    code = i18n.lang()
    if code == i18n.DEFAULT:
        return html
    for en, there in i18n.CATALOGS[code].get("landing", {}).items():
        html = html.replace(en, there)
    return html


def landing_finish(html):
    """The home page's language: its lang, canonical address and alternates, the language links, the script's strings, and
    its own links pointing at their versions in the language."""
    code, meta = i18n.lang(), i18n.META[i18n.lang()]
    html = html.replace('<link rel="canonical" href="https://tallycatalog.com/">',
                        f'<link rel="canonical" href="{SITE}{i18n.prefixed("/")}">{i18n.alternates("/")}<meta property="og:locale" content="{meta["og_locale"]}">', 1)
    html = html.replace('<script src="/static/pub.js', i18n.js() + '<script src="/static/pub.js', 1)
    if code != i18n.DEFAULT:
        note = f'<p class="why">{esc(tr("Values keep their short form in every language: K thousand, M million, B billion (10^9), T trillion (10^12)."))}</p>'
        html = i18n.localize(html.replace('<html lang="en">', f'<html lang="{meta["html_lang"]}">', 1).replace("<footer>", note + "<footer>", 1))
    return html.replace('<a class="in" href="/app">', i18n.switcher("/") + '<a class="in" href="/app">', 1)


def landing_compare(a, ta, b, tb, kind):
    ca, cb = brand.pair(subject(a), subject(b))
    return (f'<a class="strip" rel="nofollow" href="{esc(compare_path(a, b))}"><span><b>{esc(tr("Compare two numbers on one chart."))}</b> <span class="dot" style="background:{ca}"></span>{esc(shown(a))} {esc(fmt(ta["value"], ta["unit"])[0])}'
            f' &nbsp;{esc(tr("vs"))}&nbsp; <span class="dot" style="background:{cb}"></span>{esc(shown(b))} {esc(fmt(tb["value"], tb["unit"])[0])} · {esc(i18n.term(kind))}</span><span class="go">{esc(tr("Open the chart"))}</span></a>')


def track_page(q):
    body = ('<div class="crumb"><a href="/numbers">Numbers</a> / New</div><h1>Create a number</h1>'
            '<p class="q">Say which number you want. An agent searches for it, reads the value from a page it can quote, and rebuilds its past from dated sources. '
            'You see what it found before anything is published. Then the number has its own page, is read again every day, and you are told when it moves.</p>'
            f'<div class="card"><label for="trackq" style="font-weight:600;display:block;margin-bottom:8px">Which number?</label>'
            f'<input id="trackq" value="{esc(q)}" placeholder="Stripe latest valuation" style="width:100%;font:17px var(--display);padding:12px 14px;border-radius:10px;border:1px solid var(--line)">'
            '<div class="cta" style="margin-top:14px"><button class="follow" type="button" data-track="1">Find this number</button></div>'
            '<p class="meta" id="tracknote">Say what and whose: “Stripe latest valuation”, “Figma headcount”, “Vercel Pro plan price”. A free account can create one a day.</p>'
            '<div class="signin" id="signin" hidden></div><div id="preview"></div></div>'
            '<p class="meta" style="margin-top:14px">Numbers people asked for that no source could prove yet are on the <a href="/wanted">wanted list</a>.</p>')
    return shell("Create a number | Tally", "Ask Tally for a number it does not have yet: an agent finds the value, quotes its source, rebuilds its history and keeps it current.", "/track", body)


def wanted_page(rows):
    """Numbers asked for and not in the record. Each can be tried again by anyone, with a different wording or once a source exists."""
    from urllib.parse import quote
    lis = "".join(f'<li><span style="font:inherit;color:inherit;white-space:normal"><b>{esc(r["title"])}</b> <span style="color:#667085">· {esc(r["why"])}{" · asked " + str(r["n"]) + " times" if r["n"] > 1 else ""}</span></span>'
                  f'<span><a href="/track?q={quote(r["q"])}">Try to create it</a></span></li>' for r in rows)
    body = ('<div class="crumb"><a href="/numbers">Numbers</a> / Wanted</div><h1>Wanted numbers</h1>'
            '<p class="q">Numbers people asked for that the record does not have. Some were tried and no page could be quoted for them; others were only searched for. '
            'Anyone signed in can try one again.</p>' + (f'<ul class="rows">{lis}</ul>' if rows else '<p class="meta">Nothing is waiting. Every number asked for so far is in the record.</p>')
            + '<div class="cta"><a class="btn" href="/track">Create a number</a><a class="btn ghost" href="/numbers">The catalog</a></div>')
    return shell("Wanted numbers | Tally", "Numbers people asked Tally for that are not in the record yet. Anyone can try to create one.", "/wanted", body)


def compare_path(a, b):
    return f"/compare?a={a['id']}&b={b['id']}"


def compare_page(a, b, ta, tb, pa, pb, others=(), named=None):
    """Two numbers on one chart. a, b: metric rows; ta, tb: signed-out tiles; pa, pb: their public series; others: [(metric, label)] to swap in for b."""
    same = (ta["unit"] or "") == (tb["unit"] or "")
    ca, cb = brand.pair(subject(a), subject(b)) if subject(a) != subject(b) else ("#2f5bff", C2)
    paint = lambda svg, first=True: svg.replace("#2f5bff", "@A").replace(C2, "@B").replace("@A", ca if first else cb).replace("@B", cb)
    svg = paint(chart(pa, ta["unit"], step=core.stepped(a), other=(pb, tb["unit"], core.stepped(b)))) if same else ""
    twin = "" if same else (paint(chart(pa, ta["unit"], h=200, step=core.stepped(a))), paint(chart(pb, tb["unit"], h=200, step=core.stepped(b)), first=False))
    def key(m, t, pts, colour):
        txt, unit = fmt(t["value"], t["unit"])
        return (f'<a class="t" href="{number_path(m)}"><b>{logo_img(subject(m), 20)}{esc(m["title"])}<span style="display:inline-block;width:10px;height:10px;border-radius:50%;background:{colour};margin-left:8px;vertical-align:middle"></span></b>'
                f'<div class="v">{esc(txt or t.get("publication_label", "no value yet"))}<small>{esc(unit)}</small></div><div class="m">{len(pts):,} points{" since " + when(pts[0]["at"]) if pts else ""}</div></a>')
    va, vb = fmt(ta["value"], ta["unit"]), fmt(tb["value"], tb["unit"])
    title = f'{a["title"]} vs {b["title"]} | Tally'
    desc = (f'{a["title"]} ({va[0] or "no value yet"}{" " + va[1] if va[1] else ""}) compared with {b["title"]} ({vb[0] or "no value yet"}{" " + vb[1] if vb[1] else ""}), '
            "on one chart, each with its history and its source.")
    body = (f'<div class="crumb"><a href="/numbers">Numbers</a> / Compare</div><h1>{esc(subject(a))} vs {esc(subject(b))}</h1>'
            f'<p class="q">{esc(a["title"].split(" · ")[-1] if a["title"].split(" · ")[-1] == b["title"].split(" · ")[-1] else a["title"] + " and " + b["title"])}, on one chart.</p>'
            f'<div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(240px,1fr))">{key(a, ta, pa, ca)}{key(b, tb, pb, cb)}</div>')
    if svg:
        body += (f'<div class="card" style="padding:16px 16px 8px;margin-top:12px">{svg}</div><p class="meta">Both on one value axis. Every point links back to a source on the number\'s own page.</p>')
    elif twin and twin[0] and twin[1]:
        body += (f'<div class="card" style="padding:16px 16px 8px;margin-top:12px">{twin[0]}</div><div class="card" style="padding:16px 16px 8px;margin-top:10px">{twin[1]}</div>'
                 '<p class="meta">These two are measured in different units, so each has its own chart rather than sharing one with two scales.</p>')
    else:
        body += '<p class="meta" style="margin-top:14px">A chart needs at least two readings of each number; one of these has fewer so far.</p>'
    body += f'<div class="cta"><a class="btn ghost" rel="nofollow" href="{esc(compare_path(b, a))}">Swap</a><a class="btn ghost" href="/n/{a["id"]}/history.csv">CSV: {esc(subject(a))}</a><a class="btn ghost" href="/n/{b["id"]}/history.csv">CSV: {esc(subject(b))}</a></div>'
    if others:
        body += (f'<h2>Compare {esc(subject(a))} with</h2><div class="cols">' + "".join(f'<a rel="nofollow" href="{esc(compare_path(a, m))}">{esc(label)}</a>' for m, label in others) + "</div>")
    if named:  # the same kind of number for two companies has an address of its own, with the two figures in its title
        sa, sb, kind = subject(a), subject(b), plain_name({"title": what(a) if what(a).lower() == what(b).lower() else "valuation"})
        one = lambda v: (v[0] if (v[1] or "").lower().rstrip("s") in kind.lower() and v[1] else " ".join(x for x in v if x)) or "no value yet"
        title = f"{sa} vs {sb} {kind}: {one(va)} vs {one(vb)} | Tally"
        desc = f"{sa} {kind}: {one(va)}. {sb} {kind}: {one(vb)}. Both histories on one chart, every point with its source."
        said = f'<p style="font-size:17px;margin:10px 0 6px">{esc(sa)} {esc(kind)}: <b>{esc(one(va))}</b>. {esc(sb)} {esc(kind)}: <b>{esc(one(vb))}</b>.</p>'
        body = body.replace("</h1>", f" {esc(kind)}</h1>{said}", 1) + f'<div class="cta"><a class="btn ghost" href="{esc(versus_path(sa, sb))}">{esc(sa)} vs {esc(sb)}: every number</a></div>'
        return shell(title[:110], desc[:300], named, body)
    return shell(title[:110], desc[:300], compare_path(a, b), body)


def card_svg(m, t, pts):
    """A standalone chart image for embedding in a README, a post or a deck."""
    txt, unit = fmt(t["value"], t["unit"])
    inner = chart(pts, t["unit"], 600, 150, card=True, step=core.stepped(m), bars=core.by_period(m, pts))
    inner = inner[inner.index(">") + 1:inner.rindex("</svg>")] if inner else '<text x="24" y="150" font-size="13" fill="#667085">History appears after the next check.</text>'
    if publication.pending(m["id"]):
        inner = '<text x="24" y="80" font-size="13" fill="#667085">Original records retained for review. No current value published.</text>'
    since = when(pts[0]["at"]) if pts else None
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="600" height="260" viewBox="0 0 600 260" font-family="-apple-system,Segoe UI,Helvetica,Arial,sans-serif">'
            f'<rect width="600" height="260" rx="14" fill="#fff" stroke="#e1e4ea"/><text x="24" y="36" font-size="15" font-weight="600" fill="#0e1320">{esc(m["title"][:64])}</text>'
            f'<text x="24" y="76" font-size="34" font-weight="700" fill="#0e1320">{esc(txt or t.get("publication_label", "no value yet"))}<tspan font-size="13" font-weight="400" fill="#667085" dx="8">{esc(unit)}</tspan></text>'
            f'<g transform="translate(0,84)">{inner}</g>'
            f'<text x="24" y="246" font-size="11" fill="#667085">{esc("since " + since if since else "")}</text>'
            f'<text x="576" y="246" font-size="11" fill="#2f5bff" text-anchor="end" font-weight="600">tallycatalog.com</text></svg>')


def history_csv(m, pts):
    rows = ["date,value,kind,source,recipe_version"]
    for p in pts:
        kind = "source history" if p["origin"] == "source_history" else "computed from entry dates" if p["origin"] == "backfill" else "observed"
        rows.append(f'{p["at"][:10]},{p["value"]:.12g},{kind},{(p.get("url") or m.get("source_url") or "").replace(",", "%2C")},{p.get("version") or ""}')
    return "\n".join(rows) + "\n"


RANGES = (("90d", "90 days", 90), ("1y", "1 year", 365), ("5y", "5 years", 1826), ("all", "All", None))


def change_line(c):
    """Plain words for one change row (joined with its metric's title, kind and unit)."""
    if c["kind"] == "entity_added":
        return f'{fmt(float(c["before"]), c["unit"])[0]} → {fmt(float(c["after"]), c["unit"])[0]}', f'new: {c["note"]}' if c.get("note") else ""
    try:
        return f'{fmt(float(c["before"]), c["unit"])[0]} → {fmt(float(c["after"]), c["unit"])[0]}', c.get("note") or ""
    except (TypeError, ValueError):
        return f'{c["before"]} → {c["after"]}', c.get("note") or ""


def day(iso):
    return when(iso) or ""


def changes_page(rows, path="/changes", heading="What changed", intro="Numbers on Tally that moved recently. Each links to its evidence."):
    items, last = "", None
    for c in rows:
        if not publication.visible_change(c):
            continue
        if c.get("kind") in ("entity_added", "value_changed") and not core.is_major(c["kind"], c.get("before"), c.get("after"), c.get("metric_kind", "direct")):
            continue
        d = day(c["at"])
        if d != last:
            items += f'{"</ul>" if last else ""}<h2>{esc(d)}</h2><ul class="rows">'
            last = d
        a, note = change_line(c)
        items += f'<li><span style="font:inherit;color:inherit;white-space:normal"><a href="{number_path({"id": c["metric_id"]})}"><b>{esc(c["title"])}</b></a> &nbsp;{esc(a)}{" · " + esc(note) if note else ""}</span><span>{esc(c["at"][11:16])} UTC</span></li>'
    items += "</ul>" if last else '<p class="q">Nothing has moved yet.</p>'
    body = (f'<h1 style="margin-top:22px">{esc(heading)}</h1><p class="q">{esc(intro)} <a href="{esc(path.rstrip("/").replace("/changes", "") or "")}/feed.xml">Subscribe to the feed</a>.</p>{items}'
            '<div class="cta"><a class="btn" href="/app?setup=1">Get this for the companies you watch</a></div>')
    return shell(f"{heading}: funding, hiring and launches that moved | Tally", "A running list of numbers that changed: new funding rounds, new open roles, new launches, each with its source.", path, body).replace(
        "</title>", f'</title><link rel="alternate" type="application/atom+xml" href="{esc(path.rstrip("/").replace("/changes", "") or "")}/feed.xml">', 1)


def atom(rows, title, self_path):
    updated = rows[0]["at"] if rows else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = (f'<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom"><title>{esc(title)}</title><id>{SITE}{esc(self_path)}</id>'
           f'<link rel="self" href="{SITE}{esc(self_path)}"/><link href="{SITE}/changes"/><updated>{updated}</updated>')
    for c in rows:
        if not publication.visible_change(c):
            continue
        if c.get("kind") in ("entity_added", "value_changed") and not core.is_major(c["kind"], c.get("before"), c.get("after"), c.get("metric_kind", "direct")):
            continue
        a, note = change_line(c)
        out += (f'<entry><id>{SITE}/n/{c["metric_id"]}#c{c["id"]}</id><title>{esc(c["title"])}: {esc(a)}</title><link href="{SITE}{number_path({"id": c["metric_id"]})}"/>'
                f'<updated>{c["at"]}</updated><summary>{esc(note)}</summary></entry>')
    return out + "</feed>"


RACE_CSS = """.race-bar{display:flex;gap:10px;align-items:center;margin:6px 0 0;opacity:.45;transition:opacity .2s}.race-bar:hover,.race-bar:focus-within{opacity:1}.race-bar input{flex:1;min-width:80px;height:3px;accent-color:#98a2b3}.race-bar button{border:0;background:none;padding:2px 6px;font:13px var(--mono);color:#475467;cursor:pointer;border-radius:6px}.race-bar button:hover{background:#eaecf0}#race-stage{margin-top:16px}.race-l{position:relative;flex:none;width:22px;height:22px;border-radius:6px;background:#eef0f4;color:#667085;font:600 11px var(--mono);display:flex;align-items:center;justify-content:center;overflow:hidden}.race-l img{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;background:#fff}
#race-ticks{position:absolute;left:11.6em;right:0;top:0;bottom:0;pointer-events:none}#race-ticks u{position:absolute;top:0;bottom:0;border-left:1px solid #e3e6ec;padding-left:4px;font:11px var(--mono);color:#98a2b3;text-decoration:none}
.race-row{position:absolute;left:0;right:0;top:0;height:28px;display:flex;align-items:center;gap:8px;text-decoration:none;color:inherit}
.race-k{width:1.4em;flex:none;text-align:right;font:12px var(--mono);color:#98a2b3}.race-n{width:9em;flex:none;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:14px;font-weight:600;text-align:right}
.race-t{flex:1;height:24px;display:flex;align-items:center;gap:6px;min-width:0}.race-t i{display:block;height:100%;width:1%;border-radius:0 4px 4px 0;flex:none}.race-v{font:600 13px var(--mono);white-space:nowrap}
#race-day{position:absolute;right:4px;bottom:6px;text-align:right;pointer-events:none;line-height:1}#race-day b{display:block;font:700 64px var(--display);color:#d0d5dd;letter-spacing:-2px}
#race-day span{display:grid;grid-template-columns:repeat(12,1fr);width:168px;margin:4px 0 0 auto}#race-day span i{grid-column:1/-1;height:4px;border-radius:2px;background:#e3e6ec;overflow:hidden;margin-bottom:4px}#race-day span u{display:block;height:100%;background:#98a2b3}#race-day span s{font:10px var(--mono);color:#0e1320;text-decoration:none;text-align:center}#race-day em{display:block;font:600 13px var(--mono);font-style:normal;color:#e8590c;margin-top:8px;min-height:1em}
.race-note{font-size:12px;color:#667085;margin:10px 0 22px}@media(max-width:560px){.race-n{width:6.5em;font-size:12px}#race-ticks{left:8.6em}#race-day b{font-size:40px}}"""


def race_block(replay, unit):
    """The replay of a ranking: the frames as data, drawn by /static/race.js. Empty when the record holds too little history."""
    if not replay:
        return ""
    if i18n.lang() != i18n.DEFAULT:  # each bar links to its number's page in the page's language, where it has one, and names a place in it
        replay = replay | {"rows": [r | {"n": i18n.place(r.get("n")), "l": r.get("n")} | ({"p": i18n.prefixed(r["p"])} if r.get("p") and i18n.translated(r["p"]) else {}) for r in replay.get("rows", [])]}
    data = json.dumps(replay | {"unit": unit or ""}, separators=(",", ":")).replace("</", "<\\/")
    return (f'<style>{RACE_CSS}</style><div id="race"></div><script type="application/json" id="race-data">{data}</script>'
            '<script src="/static/race.js?v=8" defer></script>')


def race_embed(name, sl, replay, unit):
    """The replay alone, for another site's frame."""
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">'
            f'<title>{esc(name)} over time | Tally</title><style>{CSS}body{{margin:0;padding:14px}}</style></head><body><b style="font:600 16px var(--display)">Ranked by {esc(name)}, over time</b>'
            f'{race_block(replay, unit)}<a href="{SITE}/top/{esc(sl)}" target="_blank" rel="noopener" style="font-size:12px">Sources for every figure on Tally</a></body></html>')


def listed_tag(t):
    """Beside a company that has gone public: its place is held by its valuation at the offering."""
    if not t.get("_ipo"):
        return ""
    return (' <small style="font:11px var(--mono);color:#667085;border:1px solid #d0d5dd;border-radius:4px;padding:1px 5px;margin-left:6px" '
            f'title="{esc(tr("Listed: valued here by the market, or at its public offering"))}">{esc(tr("LISTED"))}{"" if t["_ipo"] == "listed" else " " + esc(t["_ipo"])}</small>')


def top_page(name, sl, rows, replay=None, sectors=(), who=None, group=None, noun="companies"):
    """rows: tiles with a value, already ranked. replay: race.frames() of the same ranking, or None. sectors: [(industry title,
    slug, companies)] ranked within on the same figure. who / group: this is the ranking within one industry."""
    lis = "".join(f'<li><span style="font:inherit;color:inherit"><b style="display:inline-block;width:2em;color:#667085">{i + 1}</b><a href="{number_path(t)}">{esc(shown(t))}</a>{listed_tag(t)}</span>'
                  f'<span style="font:600 16px var(--display);color:#0e1320">{esc(fmt(t["value"], t["unit"])[0])} <small style="font:12px var(--mono);color:#667085">{esc(fmt(t["value"], t["unit"])[1])}</small></span></li>' for i, t in enumerate(rows))
    lead = rows[0]
    made = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "race", sl + ".mp4")  # rendered by infra/race_video.py
    video = (f' <a href="/static/race/{sl}.mp4">{esc(tr("Watch it as a video with music"))}</a> '
             + esc(tr("(MP4, as of {day}).", day=i18n.date(datetime.fromtimestamp(os.path.getmtime(made), timezone.utc))))) if os.path.exists(made) else ""
    tname, twho, tnoun = i18n.term(name), i18n.term(who) if who else None, i18n.term(noun)
    path, h1, title = ((f"/top/{sl}/{group}", i18n.cap(tr("{who} ranked by {name}", who=twho, name=tname)), tr("Largest {who} by {name}", who=twho, name=tname)) if who
                       else (f"/top/{sl}", tr("Ranked by {name}", name=tname), i18n.cap(tr("{noun} ranked by {name}", noun=tnoun, name=tname))))
    lv = fmt(lead['value'], lead['unit'])[0]
    desc = tr("{lead} leads with {value}. {n} {who} ranked by {name}, each number with its source, from their filings with the SEC.", lead=shown(lead), value=lv, n=len(rows), who=twho, name=tname) if who else \
        tr("{lead} leads with {value}. {n} {noun} ranked by {name}, each number with its source, kept current on Tally.", lead=shown(lead), value=lv, n=len(rows), noun=tnoun, name=tname)
    crumb = f'<a href="/top">{esc(tr("Rankings"))}</a> / <a href="/top/{sl}">{esc(tname)}</a> / {esc(twho)}' if who else f'<a href="/top">{esc(tr("Rankings"))}</a> / {esc(tname)}'
    within = (f'<p class="q">{esc(tr("Within one industry:"))} ' + " · ".join(f'<a href="/top/{sl}/{gs}">{esc(i18n.term(t))}</a> ({c})' for t, gs, c in sectors) + "</p>") if sectors else ""
    note = " " + tr("A private company stands at its latest round; a listed one at its market capitalization, or at its valuation when it went public.") if sl == "latest-valuation" else ""
    replay_note = (f'<p class="q" style="margin-top:0">' + tr("Replay how this ranking changed, or {share}.", share=f'<a href="/top/{sl}?play=1">{esc(tr("share it playing"))}</a>')
                   + f'{video} {esc(tr("Embed:"))} <code>&lt;iframe src="{SITE}/embed/top/{sl}" width="640" height="520"&gt;&lt;/iframe&gt;</code></p>') if replay else ""
    body = (f'<div class="crumb">{crumb}</div><h1>{esc(h1)}</h1>{within}<p class="q">{esc(tr("{n} tracked on Tally. Each number opens to its evidence.", n=len(rows)) + note)}</p>'
            f'{race_block(replay, rows[0]["unit"])}' + replay_note +
            f'<ul class="rows">{lis}</ul><div class="cta"><a class="btn" href="/app?setup=1">{esc(tr("Track the companies you watch"))}</a><a class="btn ghost" href="/top">{esc(tr("More rankings"))}</a></div>')
    ld = ld_json(item_list(title, [(f"{shown(t)}: {' '.join(x for x in fmt(t['value'], t['unit']) if x)}", number_path(t)) for t in rows]),
                 crumbs((tr("Rankings"), "/top"), (tname, f"/top/{sl}"), *([(twho, path)] if who else [])))
    return shell(tr("{title} | Tally", title=title), desc[:300], path, body, ld)


def top_index(items):
    body = (f'<h1 style="margin-top:22px">{esc(tr("Rankings"))}</h1><p class="q">{esc(tr("Companies ranked on the numbers investors ask about. Every figure links to its source."))}</p><div class="grid">'
            + "".join(f'<a class="t" href="/top/{sl}"><b>{esc(tr("By {name}", name=i18n.term(n)))}</b><div class="m" style="margin-top:6px">{esc(tr("{n} ranked · led by {lead}", n=c, lead=lead))}</div></a>' for n, sl, c, lead in items) + "</div>")
    return shell(tr("Company rankings: funding, valuation, headcount, open roles | Tally"), tr("Companies ranked by funding, valuation, headcount, open roles and launches, each figure with its source."), "/top", body)


def plain_name(m):
    """A number's name as people type it: 'OpenAI · latest valuation' -> 'OpenAI valuation'."""
    who, _, kind = (m.get("title") or "").rpartition(" · ")
    kind = re.sub(r"^(.*), (weekly|monthly|daily|quarterly|annual)$", r"\2 \1", kind)  # 'npm downloads, weekly' -> 'weekly npm downloads'
    return re.sub(r"\s+", " ", re.sub(r"\(latest\)|\blatest\b ?", "", f"{who} {kind}".replace(" · ", " "), flags=re.I)).strip()


def named(m):
    """A number's name in a sentence: plain_name in English ('OpenAI valuation'); in another language the subject and the
    figure's translated name in that language's order ('OpenAI 最新估值', 'última valoración de OpenAI')."""
    if i18n.lang() == i18n.DEFAULT:
        return plain_name(m)
    who, _, kind = (m.get("title") or "").rpartition(" · ")
    return tr("{subject} {what}", subject=i18n.place(who) if who else shown(m), what=i18n.term(kind)) if who else i18n.term(m.get("title") or "")


def question(m):
    """The question a number answers. The English one is the record's own; in another language it is generated from the
    subject and the figure's name, never machine-translated."""
    if i18n.lang() == i18n.DEFAULT or " · " not in (m.get("title") or ""):
        return m.get("question") or ""
    who, _, kind = m["title"].rpartition(" · ")
    return tr("What is the latest {what} of {subject}?", what=i18n.term(kind), subject=i18n.place(who))


def story(m, pts):
    """One plain sentence on how a number moved over its recorded history: the line a person or an answer engine quotes.
    Empty when the history is shorter than a month."""
    pts = [p for p in pts if p.get("value") is not None]
    if m.get("period") and len(pts) >= 3:
        pts = pts[:-1]  # the period still running is not comparable with finished ones
    if len(pts) < 2:
        return ""
    day = lambda p: datetime.strptime(p["at"][:10], "%Y-%m-%d")
    first, last = pts[0], pts[-1]
    if (day(last) - day(first)).days < 30:
        return ""
    f = lambda v: re.sub(r"^(1 \w+)s$", r"\1", " ".join(x for x in fmt(v, m.get("unit")) if x))  # '1 downloads' -> '1 download'
    mon = lambda p: i18n.date(day(p), "month")
    a, b = first["value"], last["value"]
    name = named(m)
    if all(p["value"] == a for p in pts):
        return i18n.cap(tr("{name} has been {value} since {when}, the earliest Tally has on record.", name=name, value=f(a), when=mon(first)))
    if a == b:
        move = tr("the same at both ends")
    elif a > 0 and b > 0:
        r = b / a
        move = ("" if r >= 1000 or r <= 0.001 else tr("{r} times higher", r=f"{r:,.0f}") if r >= 10 else tr("{r} times higher", r=f"{r:.1f}".replace(".0", "")) if r >= 2
                else tr("up {p}%", p=f"{(r - 1) * 100:.0f}") if r > 1 else tr("down {p}%", p=f"{(1 - r) * 100:.0f}"))
    else:
        move = ""
    periodic = core.by_period(m, pts)
    out = (tr("{name} was {a} in {when_a} and {b} in {when_b}", name=name, a=f(a), when_a=mon(first), b=f(b), when_b=mon(last)) if periodic
           else tr("{name} went from {a} in {when_a} to {b} in {when_b}", name=name, a=f(a), when_a=mon(first), b=f(b), when_b=mon(last))) + (tr(", {move}", move=move) if move else "")
    top = max(pts, key=lambda p: p["value"])
    if top is not last and top is not first and b > 0 and top["value"] > b * 1.15 and mon(top) != mon(last):
        out += tr("; the highest on record is {value} in {when}", value=f(top['value']), when=mon(top))
    moves = sum(1 for x, y in zip(pts, pts[1:]) if x["value"] != y["value"])
    if not periodic and 2 <= moves <= 24 and core.stepped(m):
        out += tr(", across {n} recorded changes", n=moves)
    return i18n.cap(tr("{sentence}.", sentence=out))


def _here(p):
    """A page's address in the language being written, where it has a translation (structured data names absolute addresses)."""
    return i18n.prefixed(p) if i18n.lang() != i18n.DEFAULT and i18n.translated(p) else p


def crumbs(*steps):
    """Breadcrumb structured data: steps are (name, path)."""
    return {"@context": "https://schema.org", "@type": "BreadcrumbList",
            "itemListElement": [{"@type": "ListItem", "position": i + 1, "name": n, "item": SITE + _here(p)} for i, (n, p) in enumerate(steps)]}


def item_list(name, items):
    """An ordered list as structured data: items are (text, path)."""
    return {"@context": "https://schema.org", "@type": "ItemList", "name": name, "numberOfItems": len(items),
            "itemListElement": [{"@type": "ListItem", "position": i + 1, "name": n, "url": SITE + _here(p)} for i, (n, p) in enumerate(items)]}


def ld_json(*things):
    import json
    return json.dumps(list(things)).replace("</", "<\\/")


def on_box(m, pts, asked):
    """The value on a day someone asks about, and the box to ask with. asked: core.value_on's answer, or None."""
    if len(pts) < 2:
        return ""
    first, today = pts[0]["at"][:10], datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out = ""
    if asked:
        nice = when(asked["date"] + "T00:00:00Z") or asked["date"]
        if asked.get("value") is None:
            out = f'<div class="meta" id="on" style="color:var(--ink)"><b>{esc(tr("On {date}:", date=nice))}</b> {esc(tr("no value."))} {esc(_why(m, pts, asked))}</div>'
        else:
            txt, unit = fmt(asked["value"], m.get("unit"))
            src = asked.get("source") or ""
            host = re.sub(r"^www\.", "", src.split("/")[2]) if src.count("/") >= 2 else ""
            nxt = asked.get("next_change")
            out = (f'<div class="meta" id="on" style="color:var(--ink);font-size:15px"><b>{esc(tr("On {date}:", date=nice))} {esc(txt)}{" " + esc(unit) if unit else ""}</b>'
                   f'{" · " + esc(asked["label"]) if asked.get("label") else ""}<br><span style="color:var(--mute)">{esc(_how(m, asked))}'
                   + (" " + esc(tr("It next changed on {date}, to {value}.", date=when(nxt["date"] + "T00:00:00Z") or nxt["date"], value=" ".join(x for x in fmt(nxt["value"], m.get("unit")) if x))) if nxt else "")
                   + (" " + tr("Source: {link}.", link=f'<a href="{esc(src)}" rel="nofollow noopener">{esc(tr("web.archive.org copy") if host == "web.archive.org" else host)}</a>') if host else "") + "</span></div>")
    return out + (f'<form method="get" action="{number_path(m)}#on" class="meta" style="display:flex;gap:8px;align-items:center;flex-wrap:wrap"><label for="ond">{esc(tr("What was it on"))}</label>'
                  f'<input id="ond" type="date" name="on" min="{first}" max="{today}" value="{esc((asked or {}).get("date") or "")}" required style="font:inherit;padding:4px 8px;border:1px solid var(--line);border-radius:8px">'
                  f'<button type="submit" style="font:inherit;padding:4px 12px;border:1px solid var(--line);border-radius:8px;background:var(--card);cursor:pointer">{esc(tr("Show"))}</button></form>')


def _how(m, asked):
    """How the value on an asked day was found (core.value_on's 'how'), in the page's language."""
    if i18n.lang() == i18n.DEFAULT:
        return asked["how"]
    first, at, gap = asked.get("since") or "", asked.get("recorded_on") or "", asked.get("days_before") or 0
    d = lambda iso: when(iso + "T00:00:00Z") or iso
    if core.reported_by_period(m):
        return tr("The latest period reported by then ended on {date}.", date=d(first))
    if core.stepped(m):
        return tr("The value set on {date} still held.", date=d(first)) if asked.get("next_change") or gap == 0 else tr("The value set on {date} is the latest on record.", date=d(first))
    return tr("Recorded on that day.") if gap == 0 else tr("The nearest earlier reading, from {date} ({n} days before). Nothing is filled in between readings.", date=d(at), n=gap)


def _why(m, pts, asked):
    """Why there is no value on an asked day (core.value_on's 'why'), in the page's language."""
    if i18n.lang() == i18n.DEFAULT:
        return asked.get("why") or ""
    if publication.pending(m["id"]):
        return tr("Pending verification: original readings are retained for review.")
    if pts and asked["date"] < pts[0]["at"][:10]:
        return tr("The record of this number starts on {date}.", date=when(pts[0]["at"][:10] + "T00:00:00Z") or pts[0]["at"][:10])
    return tr("This number has no value yet.")


def number_page(m, t, ev, related=(), pts=(), rng="all", recipe=None, versions=(), compare=(), per=None, rank=None, asked=None, year=None, sector_ranks=()):
    """m: metric row, t: the signed-out tile, ev: the signed-out evidence dict (may be locked), pts: the full series."""
    txt, unit = fmt(per["value"] if per and not per["current"] else t["value"], t["unit"])
    sub = subject(m)
    subn = i18n.place(sub)  # the subject as this page names it; sub stays the key of its address
    asof = when(t.get("as_of") or t.get("last_checked"))
    told = story(m, pts) if txt and not (per and not per["current"]) else ""
    val = txt + (" " + unit if unit else "") if txt else tr(t.get("publication_label", "no value yet"))
    pts = list(pts)
    stamp = pts[-1]["at"] if pts and core.reported_by_period(m) else (t.get("as_of") or t.get("last_checked") or "")  # a quarter's figure is dated by its quarter, not by when it was read
    if pts and core.stepped(m) and not core.reported_by_period(m):  # a round or a price holds from the day it was set: the title carries that day, not today's reading
        held = pts[-1]
        for q in reversed(pts):
            if q["value"] != pts[-1]["value"]:
                break
            held = q
        stamp = held["at"]
    title = (tr("{name} history: {value} ({when}) | Tally", name=named(m), value=val, when=i18n.date(datetime.strptime(stamp[:10], "%Y-%m-%d"), "mon")) if told and asof
             else tr("{title}: {value} | Tally", title=i18n.title(m["title"]), value=val))
    form = filing(pts[-1].get("note") if pts else "")
    filed = tr(" From {subject}'s {form} filed with the SEC.", subject=subn, form=tr(FORMS[form])) if form else ""
    ask = question(m)
    desc = (f'{ask} {txt}{" " + unit if unit else ""}{tr(", as of {date}", date=asof) if asof else ""}{tr(".")}{filed} {told or tr("Tracked on Tally with its source and history.")}'[:300] if txt
            else f'{ask} {tr("Tally is tracking this and will show the value with its source as soon as one is found.")}')
    if publication.pending(m["id"]):
        desc = publication.LABEL + ". " + publication.PENDING[m["id"]]["reason"]
    lede = f'<p class="lede">{esc(told)}</p>' if told else ""
    years = sorted({p["at"][:4] for p in pts if p.get("value") is not None})
    path = number_path(m)
    if year and asked and not publication.pending(m["id"]):
        # One year of a number's history as a page of its own: where it stood at the end of that year, and each value recorded in it.
        show = lambda v: " ".join(x for x in fmt(v, t["unit"]) if x)
        mine = [p for p in pts if p["at"][:4] == str(year) and p.get("value") is not None]
        steps, last = [], object()
        for p in mine:  # each change, once: a value read again unchanged is not an event
            if p["value"] != last:
                steps.append(p)
                last = p["value"]
        end = show(asked["value"]) if asked.get("value") is not None else "no value yet"
        name, changes = plain_name(m), [q for i, q in enumerate(pts) if q.get("value") is not None and (i == 0 or q["value"] != pts[i - 1].get("value"))]
        if changes and str(year) < changes[-1]["at"][:4]:  # in a year before the listing or the sale, it was simply the company's valuation
            name = re.sub(r"\bvaluation at (IPO|acquisition)\b", "valuation", name, flags=re.I)
        said = (f"{name} in {year}: {end}" + (f" at the end of the year" if str(year) < db_today()[:4] else " so far")
                + (f", after {len(steps)} recorded value{'s' if len(steps) != 1 else ''} that year" if steps else ", unchanged from the year before") + ".")
        def src(p):
            u = p.get("url") or ""
            return f'<a href="{esc(u)}" rel="nofollow noopener">{esc(re.sub(r"^www[.]", "", u.split("/")[2]))}</a>' if u.count("/") >= 2 else ""
        rows = "".join(f'<tr><td style="white-space:nowrap">{esc(when(p["at"]) or p["at"][:10])}</td><td><b>{esc(show(p["value"]))}</b></td><td>{esc(p.get("label") or "")}</td><td>{src(p)}</td></tr>' for p in steps[:60])
        other = " · ".join(f'<a href="{path}/{y}">{y}</a>' if y != str(year) else f"<b>{y}</b>" for y in years)
        lede = (f'<div class="card" style="margin:12px 0"><b style="font-size:17px">{esc(said)}</b>'
                + (f'<div style="overflow-x:auto;margin-top:10px"><table class="pts"><tr><th>Date</th><th>Value</th><th>Event</th><th>Source</th></tr>{rows}</table></div>' if rows else "")
                + f'<p class="meta" style="margin:10px 0 0">Other years: {other} · <a href="{path}">full history</a></p></div>') + lede
        form = filing(steps[-1].get("note") if steps else "")
        if form:  # a figure read from an SEC filing: say which report it is in, which is what many people search for
            how = "worked out from" if "minus" in (steps[-1].get("note") or "") else "as reported in"  # a fourth quarter is the year less three quarters
            said = said[:-1] + f", {how} {sub}'s {FORMS[form]} for the period ending {when(steps[-1]['at']) or steps[-1]['at'][:10]}."
            title = f"{name} in {year}: {end} ({form} {'annual' if form != '10-Q' else 'quarterly'} report) | Tally"
        else:
            title = f"{name} in {year}: {end} | Tally"
        desc = (said + " " + "; ".join(f'{(when(p["at"]) or p["at"][:10])}: {show(p["value"])}' + (f' ({p["label"]})' if p.get("label") else "") for p in steps[:6]))[:300]
        path = f"{path}/{year}"
    elif len(years) >= 2 and not per:  # every year of a number's history has a page of its own: the past is what this record is for
        lede += f'<p class="meta" style="margin:6px 0 0">{esc(tr("By year:"))} ' + " · ".join(f'<a href="{path}/{y}">{y}</a>' for y in years) + "</p>"
    now_shown = not (per and not per["current"])  # a past period's page shows that period, not the latest move
    # the question answered in a sentence, where a search engine or an assistant looks for it first
    about = "about " if pts and re.match(r"(?i)\s*(about|approx)", pts[-1].get("label") or "") or pts and "(about " in (pts[-1].get("label") or "").lower() else ""  # the source gave the figure as approximate
    answer = f' <b style="color:var(--ink)">{esc(tr(about))}{esc(val)}</b>{esc(tr(", as of {date}", date=asof)) if asof else ""}{tr(".")}' if txt and now_shown and not publication.pending(m["id"]) else ""
    body = f'<div class="crumb"><a href="/numbers">{esc(tr("Numbers"))}</a> / <a href="{subject_path(sub)}">{esc(subn)}</a></div><h1>{esc(i18n.title(m["title"]))}</h1><p class="q">{esc(ask)}{answer}</p>{lede}<div class="card">'
    body += ('<div class="valrow">' + (f'<div class="val">{esc(txt)}<small>{esc(unit)}</small>{move_chip(pts, t["unit"]) if now_shown else ""}</div>' if txt else (f'<div class="none">{esc(tr("Pending verification"))}</div>' if publication.pending(m["id"]) else f'<div class="none">{esc(tr("No value yet. Tally does not guess."))}</div>'))
             + f'<button class="follow" type="button" data-follow="{m["id"]}" aria-pressed="false">{esc(tr("Follow"))}</button></div>')
    if publication.pending(m["id"]):
        body += f'<p class="meta">{esc(publication.PENDING[m["id"]]["reason"])} {esc(tr("Original records and recipe trials are retained for review. Current value, history chart and comparisons are withheld; no replacement value is inferred."))} <a href="/corrections">{esc(tr("Correction record"))}</a>.</p>'
    if per:
        tabs = "".join(f'<a href="{number_path(m)}{"" if i == 0 else "?period=" + k[:7]}" class="rg{" on" if on else ""}">{esc(lab)}</a>' for i, (k, lab, on) in enumerate(per["tabs"]))
        body += f'<div class="meta" style="display:flex;gap:10px;flex-wrap:wrap;align-items:center"><b style="color:var(--ink)">{esc(per["label"])}{esc(tr(" so far")) if per["current"] else ""}</b><span class="rgs" style="flex-wrap:wrap">{tabs}</span></div>'
    if (m.get("read_failures") or 0) >= 3:
        body += (f'<div class="meta" style="color:#b54708">{esc(tr("Tally has not been able to read this number for {n} days in a row.", n=m["read_failures"]))} '
                 + esc(tr("An agent re-researched it and could not find a page that states it; it tries again weekly.") if m.get("repaired_at") else tr("An agent is being sent to re-research it.")) + "</div>")
    made = (m.get("created_at") or "")[:10]
    if not m.get("curated") and m.get("created_by") not in (None, "system", "tally") and made:
        from datetime import timedelta as _td2
        newish = made >= (datetime.now(timezone.utc) - _td2(days=core.MIN_DAYS)).strftime("%Y-%m-%d")
        body += (f'<div class="meta">{"<b style=color:var(--accent)>" + esc(tr("New")) + "</b> · " if newish else ""}{esc(tr("created by {who} on {date}", who=who(m["created_by"]), date=when(made + "T00:00:00Z") or made))}'
                 f'{esc(tr(". It joins rankings and the front page once it has two weeks of readings.")) if newish else ""}</div>')
    if rank:
        body += f'<div class="meta"><a href="/top/{rank[3]}"><b style="color:var(--ink)">{esc(tr("#{place} of {total}", place=rank[0], total=rank[1]))}</b> {esc(tr("by {name}", name=i18n.term(rank[2])))}</a>' + "".join(
            f' · <a href="/top/{sl}/{gs}"><b style="color:var(--ink)">{esc(tr("#{place} of {total}", place=place, total=total))}</b> {esc(i18n.term(title))}</a>' for title, gs, place, total, _, sl in sector_ranks[:2]) + '</div>'
    if txt and now_shown:
        mv = last_move(pts)
        body += (f'<div class="meta">{fresh(m.get("last_checked_at"), m.get("read_failures"), core.read_every(m))}'
                 + (" · " + esc(tr("last change: {a} → {b} on {date}", a=fmt(mv[0]["value"], t["unit"])[0], b=fmt(mv[1]["value"], t["unit"])[0], date=when(mv[1]["at"]) or mv[1]["at"][:10])) + (" (" + esc(mv[1]["label"]) + ")" if mv[1].get("label") else "") if mv else " · " + esc(tr("has not changed since Tally began reading it"))) + "</div>")
    if txt and now_shown:
        body += on_box(m, list(pts), asked)
    body += (f'<div class="meta">{esc(tr(publication.LABEL)) if publication.pending(m["id"]) else esc(tr("As of {date}", date=asof)) if asof else esc(tr("Not read yet"))} · {esc(tr("followed by {n}", n=t["followers"]))} <span id="follownote" style="margin-left:6px"></span></div>'
             '<div class="signin" id="signin" hidden></div>'
             + share_bar(number_path(m), tr("{title}: {value}, with its history and source", title=i18n.title(m["title"]), value=txt + (" " + unit if unit else "") if txt else tr("no value yet"))) + '</div>')
    pts = list(pts)
    if len(pts) >= 2:
        from datetime import datetime as _dt, timedelta as _td
        days = dict((k, d) for k, _, d in RANGES).get(rng)
        cut = (_dt.strptime(pts[-1]["at"][:10], "%Y-%m-%d") - _td(days=days)).strftime("%Y-%m-%d") if days else ""
        shown = [p for p in pts if p["at"][:10] >= cut] if cut else pts
        shown = shown if len(shown) >= 2 else pts
        span = (_dt.strptime(pts[-1]["at"][:10], "%Y-%m-%d") - _dt.strptime(pts[0]["at"][:10], "%Y-%m-%d")).days
        tabs = "".join(f'<a href="{number_path(m)}{"" if k == "all" else "?range=" + k}" class="rg{" on" if k == rng else ""}">{esc(tr(lab))}</a>' for k, lab, d in RANGES if d is None or span > d * 0.6)
        hist = sum(1 for p in pts if p["origin"] == "source_history")
        note = (tr("{n} points since {date}.", n=f"{len(pts):,}", date=when(pts[0]["at"])) + " " + (tr("{n} come from the source's own records; the rest were observed by Tally.", n=f"{hist:,}") if hist else tr("All observed by Tally."))
                + (" " + tr("Computed from the entries' own dates where marked in the download.") if any(p["origin"] == "backfill" for p in pts) else ""))
        url = SITE + number_path(m)
        body += (f'<h2 style="display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap"><span>{esc(tr("{name} history", name=named(m)))}</span><span class="rgs">{tabs}</span></h2>'
                 f'<div class="card" style="padding:16px 16px 8px">{chart(shown, t["unit"], versions=() if core.by_period(m, shown) else versions, step=core.stepped(m), bars=core.by_period(m, shown), events=True)}</div><p class="meta">{esc(note)}{" " + esc(tr("Red marks show where the recipe changed.")) if versions else ""}</p>'
                 f'<div class="cta" style="margin-top:14px"><a class="btn ghost" href="/n/{m["id"]}/history.csv">{esc(tr("Download CSV"))}</a>'
                 f'<details class="emb"><summary class="btn ghost">{esc(tr("Embed this chart"))}</summary><div class="embbox"><p class="meta" style="margin:0 0 6px">{esc(tr("A live image. Paste into a README, a post or a doc."))}</p>'
                 f'<b>Markdown</b><pre>[![{esc(m["title"])}]({SITE}/n/{m["id"]}/chart.svg)]({url})</pre><b>HTML</b><pre>&lt;a href="{url}"&gt;&lt;img src="{SITE}/n/{m["id"]}/chart.svg" alt="{esc(m["title"])}" width="600"&gt;&lt;/a&gt;</pre>'
                 f'<img src="/n/{m["id"]}/chart.svg" alt="" width="420" style="max-width:100%;margin-top:6px"></div></details></div>')
    else:
        starts = tr("History starts {date}. No source keeps this number's past, so Tally builds it from here: it is read again every day.", date=when(pts[0]["at"])) if pts else ""
        body += (f'<p class="meta" style="margin-top:14px">{esc(starts)}</p>'
                 if pts else f'<p class="meta" style="margin-top:14px">{esc(tr("No reading yet. History starts with the first value Tally can quote."))}</p>')
    if compare:
        body += (f'<h2>{esc(tr("Compare on one chart"))}</h2><div class="chips">' + "".join(f'<a rel="nofollow" href="{esc(compare_path(m, o))}">{esc(tr("vs {name}", name=i18n.place(label)))}</a>' for o, label in compare) + "</div>")
    if not ev.get("locked"):
        if m["kind"] == "direct":
            o = ev.get("observation") or {}
            if o.get("quote") or o.get("evidence_url"):
                body += f"<h2>{esc(tr('Evidence'))}</h2>" + (quote_block(o["quote"]) if o.get("quote") else "") + (
                    f'<p class="meta">{tr("Source: {link}", link=f"""<a href="{esc(o["evidence_url"])}" rel="nofollow noopener">{esc(o["evidence_url"])}</a>""")}</p>' if o.get("evidence_url") else "")
        else:
            es = ev.get("entries") or []
            if es:
                rows = "".join(f'<li>{(f"""<a href="{esc(e["url"])}" rel="nofollow noopener">{esc(e["title"])}</a>""" if e.get("url") else esc(e["title"]))}'
                               f'<span>{esc(fmt(e["value"], m["unit"])[0]) if e.get("value") is not None else esc(e.get("date") or "")}</span></li>' for e in es[:40])
                body += f'<h2>{esc(tr("The {n} entries behind this number", n=len(es)))}{", " + esc(per["label"]) if per else ""}</h2><ul class="rows">{rows}</ul>' + (f'<p class="meta">{esc(tr("{n} more in the app.", n=len(es) - 40))}</p>' if len(es) > 40 else "")
    else:
        body += f'<p class="meta" style="margin-top:14px">{esc(tr("The live value, its source and the full list of entries are in the app."))}</p>'
    body += points_table(m, pts) + use_box(m, t, pts)
    if recipe:
        body += (f'<h2>{esc(tr("Recipe"))} <span style="font:13px var(--mono);color:#667085;font-weight:400">{esc(tr("version {n}", n=recipe["version"]))}</span></h2>'
                 f'<p class="q" style="margin:0 0 10px">{esc(tr("How this number is obtained, in plain words, with every earlier version. Anyone signed in can improve it; a change counts only if an agent can verify it."))}</p>'
                 f'<div class="cta" style="margin-top:0"><a class="btn ghost" href="/n/{m["id"]}/recipe">{esc(tr("Read or improve the recipe"))}</a><a class="btn ghost" href="/n/{m["id"]}/recipe#how">{esc(tr("See how it was produced"))}</a></div>')
    body += f'<div class="cta"><a class="btn ghost" href="{subject_path(sub)}">{esc(tr("More about {subject}", subject=subn))}</a><a class="btn ghost" href="/track">{esc(tr("Create a number that is not here"))}</a></div>'
    if related:
        body += f'<h2>{esc(tr("More about {subject}", subject=subn))}</h2><div class="grid">{"".join(tile_link(r) for r in related[:8])}</div>'
    ld = None
    if txt:
        import json
        answer = tr("{value}{asof}, according to the source Tally tracks.", value=f'{txt}{" " + unit if unit else ""}', asof=tr(", as of {date}", date=asof) if asof else "")
        page = SITE + i18n.prefixed(number_path(m))
        data = {"@context": "https://schema.org", "@type": "Dataset", "name": i18n.title(m["title"]), "description": desc[:500], "url": page, "license": LICENSE_URL, "isAccessibleForFree": True,
                "creator": {"@type": "Organization", "name": "Tally", "url": SITE}, "variableMeasured": i18n.term(m["title"].split(" · ")[-1]), "keywords": [subn, i18n.term(m["title"].split(" · ")[-1]), tr("history")],
                "distribution": [{"@type": "DataDownload", "encodingFormat": "text/csv", "contentUrl": f"{SITE}/n/{m['id']}/history.csv"},
                                 {"@type": "DataDownload", "encodingFormat": "application/json", "contentUrl": f"{SITE}/n/{m['id']}.json"}]}
        if len(pts) >= 2:
            data["temporalCoverage"] = f'{pts[0]["at"][:10]}/{pts[-1]["at"][:10]}'
            data["dateModified"] = changed_on(pts)
        if i18n.lang() != i18n.DEFAULT:
            data["inLanguage"] = i18n.META[i18n.lang()]["html_lang"]
        asked = [{"@type": "Question", "name": ask, "acceptedAnswer": {"@type": "Answer", "text": answer}}]
        if told:
            asked.append({"@type": "Question", "name": tr("How has {name} changed over time?", name=named(m)), "acceptedAnswer": {"@type": "Answer", "text": told}})
        ld = ld_json({"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": asked}, data,
                     crumbs((tr("Numbers"), "/numbers"), (subn, subject_path(sub)), (i18n.title(m["title"]), number_path(m))))
    return shell(title, desc, path, body, ld, image=f"/n/{m['id']}/card.png")


def quote_block(q):
    """A quote from the source, verbatim. On a page in another language it is marked as the source's language (the record's
    quotes are read from English pages unless they hold Chinese characters) and said to be quoted as written."""
    if i18n.lang() == i18n.DEFAULT:
        return f'<blockquote>{esc(q)}</blockquote>'
    src = "zh" if re.search(r"[\u4e00-\u9fff]", q or "") else "en"
    return (f'<blockquote lang="{src}" translate="no">{esc(q)}</blockquote>'
            f'<p class="meta" style="margin:4px 0 0">{esc(tr("Quoted verbatim from the source, in its own language."))}</p>')


FORMS = {"10-K": "annual report (Form 10-K)", "20-F": "annual report (Form 20-F)", "40-F": "annual report (Form 40-F)", "10-Q": "quarterly report (Form 10-Q)"}


def filing(note):
    """The SEC form a point was read from ("10-K filed 2026-10-07" -> "10-K"), or None."""
    m = re.search(r"\b(10-K|10-Q|20-F|40-F)\b", note or "")
    return m.group(1) if m else None


def changed_on(pts):
    """The day a number last took a new value (not the day it was last re-read and found the same)."""
    pts = [p for p in pts if p.get("value") is not None]
    if not pts:
        return None
    at = pts[-1]["at"]
    for p in reversed(pts):
        if p["value"] != pts[-1]["value"]:
            break
        at = p["at"]
    return at[:10]


def points_table(m, pts, limit=40):
    """Every point of the history with the page it was read from: the past is as checkable as today's value."""
    if len(pts) < 2:
        return ""
    kinds = KINDS
    runs = []  # readings that repeat the same value from the same page are one row: first day to last day
    for p in pts:
        key = (p["value"], p.get("url") or "", p["origin"] == "source_history", p.get("label") or "")
        if runs and runs[-1]["key"] == key:
            runs[-1]["to"] = p["at"]
        else:
            runs.append({"key": key, "from": p["at"], "to": p["at"], "p": p})
    rows = ""
    for r in reversed(runs[-limit:]):
        p = r["p"]
        day = lambda iso: i18n.date(datetime.strptime(iso[:10], "%Y-%m-%d"), "short")
        tm = lambda iso: f'<time datetime="{iso[:10]}">{day(iso)}</time>'
        span = tm(r["from"]) if r["from"][:10] == r["to"][:10] else tr("{a} to {b}", a=tm(r["from"]), b=tm(r["to"]))
        url = p.get("url") or (m.get("source_url") if p["origin"] != "source_history" else "")
        host = re.sub(r"^www\.", "", url.split("/")[2]) if url and url.count("/") >= 2 else ""
        src = f'<a href="{esc(url)}" rel="nofollow noopener">{esc(tr("web.archive.org copy") if host == "web.archive.org" else host)}</a>' if host else (esc(tr("the entries below")) if m["kind"] == "count" else "")
        note = p.get("note") if p["origin"] == "source_history" and p.get("note") and not str(p.get("note")).startswith("recipe v") else ""
        note = (str(p["note"]).split(": ", 1)[1][:140] if str(p.get("note") or "").startswith("recipe v") and ": " in str(p["note"]) and "running total" not in str(p["note"]) else note)
        rows += (f'<tr><td>{span}</td><td>{esc(" ".join(x for x in fmt(p["value"], m.get("unit")) if x))}{"<br><span style=color:#667085>" + esc(p["label"]) + "</span>" if p.get("label") else ""}</td>'
                 f'<td>{src}<span style="color:#667085"> · {esc(note or tr(kinds.get(p["origin"], "read by Tally")))}</span></td></tr>')
    more = f'<p class="meta">{tr("{n} earlier rows are in the {csv}, each with its source.", n=len(runs) - limit, csv=f"""<a href="/n/{m["id"]}/history.csv">CSV</a>""")}</p>' if len(runs) > limit else ""
    return (f'<h2>{esc(tr("Where each point comes from"))}</h2><div style="overflow-x:auto"><table class="pts"><tr><th>{esc(tr("When"))}</th><th>{esc(tr("Value"))}</th><th>{esc(tr("Source"))}</th></tr>{rows}</table></div>{more}')


GROUPS = ("Money", "Customers and usage", "Prices and plans", "People", "Compute", "Other")
_CAT = ((re.compile(r"\bipo\b", re.I), "Money"),
        (re.compile(r"price|plan\b|seat|per million|mtok|rate limit|spend cap|\btier", re.I), "Prices and plans"),
        (re.compile(r"employee|headcount|\broles?\b|hiring|job post|staff", re.I), "People"),
        (re.compile(r"customer|users?\b|stars|downloads|rating|launches|subscribers|traffic|installs", re.I), "Customers and usage"),
        (re.compile(r"compute|gigawatt|\bgw\b|capacity|commitments|committed spend|chips|data cent", re.I), "Compute"),
        (re.compile(r"valuation|funding|round|revenue|loss|income|profit|cash|debt|indebted|retention|raised|placement|shares|capital|investment|fund size|deals", re.I), "Money"))


def category(m):
    """Which part of a company's board a number belongs to, from what it measures."""
    what = (m.get("title") or "").split(" · ", 1)[-1] if (m.get("company") or "") else (m.get("title") or "")
    what = (m.get("title") or "") if " · " not in (m.get("title") or "") else what + " " + (m.get("title") or "").split(" · ")[0]
    return next((g for rx, g in _CAT if rx.search(what)), "Other")


def what(m):
    """What a number measures, without whose it is: 'Claude Opus (latest) · API input price' -> 'API input price'."""
    return (m.get("title") or "").split(" · ")[-1].strip()


def db_today():
    import db
    return db.now()[:10]


def kind(m):
    """What a number measures, for putting two companies side by side: a valuation is a valuation whether it is a private
    company's latest, a listed company's at its IPO, or an acquired company's at the sale."""
    k = what(m).lower()
    return "latest valuation" if k in ("valuation at ipo", "valuation at acquisition") else k


def logo_img(name, size=22):
    """A company's logo beside its name; it removes itself when there is none."""
    return (f'<img src="/logo/{slug(name)}.png" alt="" width="{size}" height="{size}" loading="lazy" onerror="this.remove()" '
            f'style="border-radius:{max(4, size // 4)}px;background:#fff;border:1px solid #e1e4ea;vertical-align:middle;margin-right:{max(6, size // 3)}px;object-fit:contain">')


def versus_path(a, b):
    return f"/vs/{slug(a)}/{slug(b)}"


def versus_kind_path(a, b, kind):
    """The address of one kind of number for two companies, names in alphabetical order: /vs/anthropic/openai/annual-revenue."""
    x, y = sorted((a, b), key=slug)
    return f"/vs/{slug(x)}/{slug(y)}/{slug(kind)}"


def _pair_spark(pa, pb, step_a=False, step_b=False, w=132, h=34, colours=("#2f5bff", "#e8590c")):
    """Two histories on one small chart, sharing one value axis from zero, so the gap between the lines is the real gap."""
    from datetime import datetime as _dt
    stamp = lambda ps: [_dt.strptime(p["at"][:10], "%Y-%m-%d").timestamp() for p in ps]
    pa, pb = _thin([p for p in pa if p.get("value") is not None], 80), _thin([p for p in pb if p.get("value") is not None], 80)
    if len(pa) < 2 or len(pb) < 2:
        return ""
    ta, tb, va, vb = stamp(pa), stamp(pb), [p["value"] for p in pa], [p["value"] for p in pb]
    t0, t1, hi = min(ta[0], tb[0]), max(ta[-1], tb[-1]), max(va + vb) or 1
    t1 = t1 if t1 > t0 else t0 + 1
    X = lambda t: 4 + (t - t0) / (t1 - t0) * (w - 8)
    Y = lambda v: 4 + (1 - max(v, 0) / hi) * (h - 8)
    out = ""
    for ts, vs, col, st in ((ta, va, colours[0], step_a), (tb, vb, colours[1], step_b)):
        out += (f'<path d="{_line(ts, vs, X, Y, st)}" fill="none" stroke="{col}" stroke-width="1.75" stroke-linejoin="round"/>'
                f'<circle cx="{X(ts[-1]):.1f}" cy="{Y(vs[-1]):.1f}" r="2.6" fill="{col}" stroke="#fff" stroke-width="1"/>')
    return f'<svg viewBox="0 0 {w} {h}" width="{w}" height="{h}" aria-hidden="true" style="display:block"><line x1="4" x2="{w - 4}" y1="{h - 4}" y2="{h - 4}" stroke="#e1e4ea"/>{out}</svg>'


FILED_LEAD = ("annual revenue", "annual net income", "total assets")


def filed_lead(a, b, by_a, by_b):
    """One sentence answering a comparison of two listed companies from the SEC figures both have, or "" when they have none:
    "Coca-Cola's annual revenue was $47.1B in 2025, PepsiCo's $93B; annual net income $10.6B and $9.6B." by_*: {kind: [rows]}."""
    def got(by, k):
        rows = by.get(k) or []
        if len(rows) != 1 or not (rows[0][0].get("skill") or "").startswith("free|sec|") or rows[0][1]["value"] is None:
            return None
        return fmt(rows[0][1]["value"], rows[0][1]["unit"])[0], rows[0][0]

    def period(k, m):
        """When the value is for, from the filing's note ("Revenues, period ending 2025-12-31: …"): "in 2025", "in fiscal 2026"
        for a year ending in January, "at the end of September 2026" for a balance; "" when the note does not say."""
        p = re.search(r"period ending (\d{4})-(\d\d)-\d\d", (core.latest_obs(m["id"]) or {}).get("quote") or "")
        if not p:
            return ""
        if not k.startswith("annual"):
            return f" at the end of {datetime(int(p[1]), int(p[2]), 1).strftime('%B %Y')}"
        return f" in {p[1]}" if p[2] == "12" else f" in fiscal {p[1]}"
    both = [(k, x, y) for k in FILED_LEAD if (x := got(by_a, k)) and (y := got(by_b, k))]
    if not both:
        return ""
    (k, (va, ma), (vb, mb)), rest = both[0], both[1:]
    pa, pb = period(k, ma), period(k, mb)
    out = f"{a}'s {k} {'were' if k.endswith('s') else 'was'} {va}{pa}, {b}'s {vb}{pb if pb != pa else ''}"
    return out + "".join(f"; {k2} {x[0]} and {y[0]}" for k2, x, y in rest) + "."


def versus_page(a, b, rows_a, rows_b):
    """Two companies side by side: every kind of number both have, each side's values drawn as bars on one scale per row,
    how far apart they are in words, and the two histories on one small chart. rows_*: [(metric, tile, number of history points)]."""
    def cell(rows, top, colour):
        out = ""
        for m, t, n in rows:
            v = t["value"]
            txt = " ".join(x for x in fmt(v, t["unit"]) if x) or "no value yet"
            width = 0 if not v or not top else max(2, round(abs(v) / top * 100))
            line = m["title"].split(" · ")[0]
            tip = f'{m["title"]}: {txt}' + (f', as of {when(t.get("as_of") or t.get("last_checked"))}' if (t.get("as_of") or t.get("last_checked")) else "")
            out += (f'<a class="vv" href="{number_path(m)}" title="{esc(tip)}"><b>{esc(txt)}</b>'
                    + (f' <span>{esc(line)}</span>' if line not in (a, b) else "")
                    + f'<i><u style="width:{width}%;background:{colour}"></u></i></a>')
        return out

    def gap(ra, rb):
        """How far apart the two are, in words, when each side has exactly one value."""
        if len(ra) != 1 or len(rb) != 1:
            return ""
        x, y = ra[0][1]["value"], rb[0][1]["value"]
        if x is None or y is None or x <= 0 or y <= 0:
            return ""
        hi_name, r = (a, x / y) if x >= y else (b, y / x)
        if r < 1.02:
            return '<span class="gap">level</span>'
        return f'<span class="gap"><b>{esc(hi_name)}</b> {f"{r:.1f}×".replace(".0×", "×") if r >= 2 else f"+{(r - 1) * 100:.0f}%"}</span>'

    ca, cb = brand.pair(a, b)  # each company in the colour people know it by
    by_a, by_b = {}, {}
    for r in rows_a:
        by_a.setdefault(kind(r[0]), []).append(r)
    for r in rows_b:
        by_b.setdefault(kind(r[0]), []).append(r)
    both = [k for k in by_a if k in by_b]
    groups = {}
    for k in both:
        groups.setdefault(category(by_a[k][0][0]), []).append(k)
    body = (f'<div class="crumb"><a href="/numbers">Numbers</a> / Compare</div>'
            f'<h1 style="display:flex;align-items:center;flex-wrap:wrap;gap:4px 12px"><span style="white-space:nowrap">{logo_img(a, 40)}{esc(a)}</span><span style="color:var(--mute);font-weight:500">vs</span><span style="white-space:nowrap">{logo_img(b, 40)}{esc(b)}</span></h1>'
            f'<!--vslead--><p class="q">{len(both)} kinds of number tracked for both. In each row the two bars share one scale, so their lengths compare directly; the small chart shows both histories on one axis and opens the full comparison.</p>'
            f'{share_bar(versus_path(a, b), f"{a} vs {b} in numbers, each with its history and source")}')
    trs = ""  # one table for every group, so the two companies' values sit in the same two columns all the way down
    for g in GROUPS:
        if g not in groups:
            continue
        trs += f'<tr class="grp"><td colspan="4">{g}</td></tr>'
        for k in sorted(groups[g]):
            ra, rb = by_a[k], by_b[k]
            top = max([abs(t["value"]) for _, t, _ in ra + rb if t["value"] is not None] or [0])
            pa, pb = next((r for r in ra if r[2] >= 2), None), next((r for r in rb if r[2] >= 2), None)
            spark = ""
            if pa and pb and len(ra) == 1 and len(rb) == 1:
                svg = _pair_spark(core.series(pa[0]["id"]), core.series(pb[0]["id"]), core.stepped(pa[0]), core.stepped(pb[0]), colours=(ca, cb))
                spark = f'<a rel="nofollow" href="{esc(compare_path(pa[0], pb[0]))}" title="Both histories on one chart" aria-label="{esc(what(ra[0][0]))}: both histories on one chart">{svg}</a>' if svg else ""
            label = esc(what(ra[0][0]))
            if len(ra) == 1 and len(rb) == 1 and subject(ra[0][0]) == a and subject(rb[0][0]) == b:
                label = f'<a href="{esc(versus_kind_path(a, b, kind(ra[0][0])))}" style="color:inherit">{label}</a>'
            trs += f'<tr><td>{label}</td><td>{cell(ra, top, ca)}</td><td>{cell(rb, top, cb)}</td><td>{gap(ra, rb)}{spark}</td></tr>'
    if trs:
        key = lambda name, col: f'{logo_img(name, 22)}{esc(name)}<span title="{esc(name)}\'s colour in the bars and charts below" style="display:inline-block;width:10px;height:10px;border-radius:50%;background:{col};margin-left:8px;vertical-align:middle"></span>'
        body += (f'<div style="overflow-x:auto;margin-top:18px"><table class="pts vs"><colgroup><col style="width:27%"><col style="width:27%"><col style="width:27%"><col style="width:19%"></colgroup>'
                 f'<thead><tr><th></th><th>{key(a, ca)}</th><th>{key(b, cb)}</th><th>Gap and history</th></tr></thead><tbody>{trs}</tbody></table></div>')
    for name, mine, other in ((a, by_a, by_b), (b, by_b, by_a)):
        only = [r for k, rs in mine.items() if k not in other for r in rs]
        if only:
            body += (f'<h2>Only tracked for {esc(name)}</h2><div class="chips">' + "".join(f'<a href="{number_path(m)}">{esc(what(m))}</a>' for m, t, n in only[:40]) + "</div>")
    body += f'<div class="cta"><a class="btn ghost" href="{subject_path(a)}">{esc(a)} in numbers</a><a class="btn ghost" href="{subject_path(b)}">{esc(b)} in numbers</a><a class="btn ghost" href="{versus_path(b, a)}">Swap</a></div>'
    css = ("<style>table.vs{table-layout:fixed;min-width:640px}table.vs td{vertical-align:top;padding:11px 6px}table.vs td:first-child{white-space:normal;color:var(--ink);font:15px var(--display)}"
           "table.vs td:nth-child(2),table.vs td:nth-child(3){font-weight:400;white-space:normal;padding-right:18px}"
           "table.vs thead th{position:sticky;top:0;background:var(--paper);z-index:1}table.vs th:nth-child(2),table.vs th:nth-child(3){color:var(--ink);font:600 15px var(--display);text-transform:none;letter-spacing:0}"
           "table.vs tr.grp td{font:600 19px var(--display);letter-spacing:-.02em;color:var(--ink);padding:26px 6px 8px;border-bottom:1px solid var(--ink)}"
           ".vv{display:block;text-decoration:none;margin-bottom:8px}.vv:last-child{margin-bottom:0}.vv b{font:600 16px var(--display);font-variant-numeric:tabular-nums;color:var(--ink)}.vv span{color:var(--mute);font-size:13px}"
           ".vv i{display:block;height:8px;margin-top:5px;background:transparent;border-left:1px solid #c9ced8}.vv u{display:block;height:8px;border-radius:0 4px 4px 0;text-decoration:none}"
           ".vv:hover b{color:var(--accent)}.gap{display:block;font:13px var(--display);color:var(--mute);margin-bottom:5px}.gap b{color:var(--ink);font-weight:600}</style>")
    one = lambda rows: " ".join(x for x in fmt(rows[0][1]["value"], rows[0][1]["unit"]) if x) or "no value yet"
    listed = [(f"{by_a[k][0][0]['title'].split(' · ')[-1]}: {a} {one(by_a[k])}, {b} {one(by_b[k])}", number_path(by_a[k][0][0])) for g in GROUPS if g in groups for k in sorted(groups[g])]
    # What people search these pages for comes first in the title and the description: revenue, valuation, funding, people.
    WANT = ("run-rate revenue", "latest valuation", "valuation at ipo", "valuation at acquisition", "annual revenue", "total funding raised", "quarterly revenue", "employee count", "headcount", "github stars")
    heads = [k for k in WANT if k in both and len(by_a[k]) == 1 and len(by_b[k]) == 1 and by_a[k][0][1]["value"] is not None and by_b[k][0][1]["value"] is not None]
    short = lambda k: "valuation" if k == "latest valuation" else re.sub(r"^(latest|total) ", "", what(by_a[k][0][0])).replace(" raised", "")  # as the record writes it: "GitHub stars"
    bare = lambda rows, k: one(rows) if (rows[0][1]["unit"] or "").lower().rstrip("s") not in k else (fmt(rows[0][1]["value"], rows[0][1]["unit"])[0] or "no value yet")  # "33,341", not "33,341 stars", after "GitHub stars"
    pairs = [(short(k), bare(by_a[k], k), bare(by_b[k], k)) for k in heads]
    lead = "; ".join(f"{k}: {a} {va}, {b} {vb}" for k, va, vb in pairs[:3]) or "; ".join(x for x, _ in listed[:2])
    said = filed_lead(a, b, by_a, by_b) or " ".join(f"{k[0].upper() + k[1:]}: {a} {va}, {b} {vb}." for k, va, vb in pairs[:3])
    body = body.replace("<!--vslead-->", f'<p style="font-size:17px;margin:10px 0 6px">{esc(said)}</p>' if said else "")
    x, y = sorted((a, b), key=slug)
    ld = ld_json(item_list(f"{a} vs {b} in numbers", listed), crumbs(("Numbers", "/numbers"), (a, subject_path(a)), (f"{a} vs {b}", versus_path(x, y)))) if listed else None
    kinds = ", ".join(plain_name({"title": x.split(":")[0]}) for x, _ in listed[:4]) or "side by side"
    title = f"{a} vs {b}: {kinds} | Tally"[:110]
    if pairs:  # the figures themselves, as many as fit a search result's title
        title = f"{a} vs {b}"
        for i, (k, va, vb) in enumerate(pairs[:3]):
            more = f"{': ' if i == 0 else ', '}{k} {va} vs {vb}"
            if len(title + more) > 92 and i:
                break
            title += more
        title += " | Tally"
    return shell(title,
                 f"{a} and {b} compared number by number. {lead + '. ' if lead else ''}{len(both)} figures tracked for both, each with its history and its source."[:300], versus_path(x, y), css + body, ld)


def industry_block(name, ind):
    """Where a listed company stands among its industry's companies, and the ones nearest it in size, as links."""
    if not ind:
        return ""
    places = " · ".join(f'<a href="{esc(u)}"><b>{esc(tr("#{place} of {total}", place=p, total=n))}</b> {esc(tr("by {name}", name=i18n.term(fig)))}</a>' for fig, u, p, n in ind["places"][:8])
    peers = " · ".join(f'<a href="{subject_path(x)}">{esc(i18n.place(x))}</a>' for x in ind["peers"])
    return (f'<h2>{esc(tr("Among {group}", group=i18n.term(ind["title"])))}</h2><p class="meta">{tr("{name} ranks {places}.", name=esc(name), places=places)}</p>'
            + (f'<p class="meta">{esc(tr("Similar in size:"))} {peers}</p>' if peers else ""))


HUB_OF = {"listed": "companies", "private": "companies", "country": "countries", "state": "states", "project": "projects", "model": "models"}
_REPO_URL = {"GitHub": "https://github.com/{}", "npm": "https://www.npmjs.com/package/{}", "PyPI": "https://pypi.org/project/{}/",
             "crates.io": "https://crates.io/crates/{}", "Docker Hub": "https://hub.docker.com/r/{}", "Hugging Face": "https://huggingface.co/{}"}


def annual_form(series):
    """The SEC form a listed company files its annual report on (10-K, or 20-F / 40-F for a foreign issuer), from its points;
    the quarterly 10-Q when that is all there is."""
    seen = [f for pts in series.values() for p in pts[-3:] if (f := filing(p.get("note")))]
    return next((f for f in ("10-K", "20-F", "40-F") if f in seen), "10-Q" if "10-Q" in seen else None)


def type_header(name, info, series=None):
    """The line under a subject's name: a badge saying what it is (linking to the hub of its kind), then what identifies it:
    ticker, industry and filing form; region and ISO code; repository and registry."""
    import taxonomy as tx
    if not info:
        return ""
    k = info["type"]
    badge = f'<span class="tbadge tb-{esc(k)}">{esc(i18n.term(tx.TYPE_LABEL[k]))}</span>'
    if k in HUB_OF:
        badge = f'<a href="/{HUB_OF[k]}" style="text-decoration:none">{badge}</a>'
    bits = []
    if k == "listed":
        if info.get("ticker"):
            bits.append(tr("Ticker {ticker}", ticker=f'<b>{esc(info["ticker"])}</b>'))
        if info.get("industry"):
            bits.append(esc(info["industry"]))
        form = annual_form(series or {})
        if form:
            bits.append(esc(tr("Files annual reports on Form {form} with the SEC", form=form) if form != "10-Q" else tr("Files quarterly reports on Form {form} with the SEC", form=form)))
    elif k == "country":
        bits += [esc(x) for x in (i18n.term(info.get("region")), info.get("iso") and f'ISO {info["iso"]}') if x]
    elif k == "state" and info.get("code"):
        bits.append(f'{esc(tr("United States"))} · <b>{esc(info["code"])}</b>')
    elif k in ("project", "model") and info.get("registry"):
        repo, reg = info.get("repo"), info["registry"]
        url = _REPO_URL.get(reg, "").format(repo) if repo else ""
        bits.append(tr("{repo} on {registry}", repo=f'<a href="{esc(url)}" rel="noopener">{esc(repo)}</a>', registry=esc(reg)) if url else esc(reg))
        if info.get("also"):
            bits.append(esc(tr("also {list}", list=", ".join(info["also"]))))
    css = ('<style>.thead{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;margin:4px 0 0;font-size:15px;color:#475467}.thead b{color:var(--ink)}'
           '.tbadge{display:inline-block;font:600 12px var(--mono);letter-spacing:.04em;text-transform:uppercase;padding:4px 9px;border-radius:7px;background:#eef0f4;color:#475467}'
           '.tb-listed{background:#e8efff;color:#2f5bff}.tb-private{background:#f3eaff;color:#7a3ff2}.tb-country{background:#e6f6ee;color:#0a8f5b}.tb-state{background:#e5f4f7;color:#0b7285}'
           '.tb-project{background:#fff1e6;color:#c4520a}.tb-model{background:#fdeaf1;color:#c4255c}</style>')
    return f'{css}<p class="thead">{badge}{"".join(f"<span>{b}</span>" for b in bits)}</p>'


def subject_page(name, tiles, metrics=None, series=None, rivals=(), ticker=None, industry=None, info=None, alternatives=False):
    have = [t for t in tiles if t["value"] is not None]
    nm = i18n.place(name)  # the name as this page says it (a country or a state in the page's language); name stays the key
    bits = []
    for t in have[:4]:
        txt, unit = fmt(t["value"], t["unit"])
        bits.append(f'{i18n.term(t["title"].split(" · ")[-1])} {txt}{" " + unit if unit else ""}')
    title = tr("{title} | Tally", title=f"{nm}{f' ({ticker})' if ticker else ''}: {tr(', ').join(i18n.term(x.split(' · ')[-1]) for x in [t['title'] for t in tiles][:4])}")
    desc = tr("{name} in numbers: {figures}. Each with its source and history, kept current on Tally.", name=nm, figures=tr("; ").join(bits)) if bits else tr("Numbers Tally tracks about {name}, each with its source.", name=nm)
    chip = f'<span style="font:500 16px var(--mono);color:var(--mute);letter-spacing:0;border:1px solid var(--line);border-radius:7px;padding:3px 8px">{esc(ticker)}</span>' if ticker and not info else ""  # the line under the name says it otherwise
    series = series or {}
    order = sorted(tiles, key=lambda t: (-min(len(series.get(t["id"], [])), 3), t["value"] is None))
    card = lambda t: landing_card(metrics[t["id"]], t, series.get(t["id"], [])) if t["value"] is not None and metrics and t["id"] in metrics else tile_link(t)
    import taxonomy as tx
    by, country = {}, (info or {}).get("type") in tx.GEOGRAPHIC
    for t in order:  # the same categories as the catalog's filters: Financials, Valuation & funding, Hiring, … Economy
        by.setdefault(tx.CATEGORY_LABEL[tx.category(t["title"], country)], []).append(t)
    groups = [label for _, label in tx.CATEGORIES]
    if len(tiles) >= 6 and len(by) > 1:  # a long board is read by what its numbers are about (the anchors keep their English names in every language)
        jump = " · ".join(f'<a href="#{slug(g)}">{esc(i18n.term(g))} <span style="color:#667085">{len(by[g])}</span></a>' for g in groups if g in by)
        cards = f'<p class="meta" style="margin:0 0 4px">{jump}</p>' + "".join(f'<h2 id="{slug(g)}" style="margin:26px 0 10px">{esc(i18n.term(g))}</h2><div class="cards">{"".join(card(t) for t in by[g])}</div>' for g in groups if g in by)
        cards = f'</div>{cards}<div>'
    else:
        cards = "".join(card(t) for t in order)
    charted = sum(1 for t in tiles if len(series.get(t["id"], [])) >= 2)
    body = (f'<div class="crumb"><a href="/numbers">{esc(tr("Numbers"))}</a> / {esc(nm)}</div><h1 style="display:flex;align-items:center;gap:14px"><img src="/logo/{slug(name)}.png" alt="" width="44" height="44" style="border-radius:11px;background:#fff;border:1px solid #e1e4ea" onerror="this.remove()">{esc(tr("{name} in numbers", name=nm))}{chip}</h1>'
            f'{type_header(name, info, series)}<p class="q">{esc(tr("{n} numbers about {name}", n=len(tiles), name=nm) + (tr(", {n} with a history to chart", n=charted) if charted else "") + tr(". Each opens to its evidence, its past and its source."))}</p>'
            f'{share_bar(subject_path(name), tr("{name} in numbers: ", name=nm) + tr("; ").join(bits[:3]))}'
            + (f'<p class="meta" style="margin-top:12px">{esc(tr("Compare side by side:"))} ' + " · ".join(f'<a href="{versus_path(name, r)}"><b>{esc(tr("{a} vs {b}", a=nm, b=i18n.place(r)))}</b></a>' for r in rivals) + "</p>" if rivals else "")
            + (f'<p class="meta"><a href="{subject_path(name)}/alternatives"><b>{esc(tr("Alternatives to {name}", name=nm))}</b></a></p>' if alternatives else "")
            + industry_block(nm, industry) +
            f''
            f'<div class="cards" style="margin-top:18px">{cards}</div>'
            f'<div class="cta"><a class="btn" href="/app?q={esc(name)}">{esc(tr("Follow these on your board"))}</a><a class="btn ghost" href="/numbers">{esc(tr("The whole catalog"))}</a></div>')
    ld = ld_json(item_list(tr("{name} in numbers", name=nm), [(f"{i18n.title(t['title'])}: {' '.join(x for x in fmt(t['value'], t['unit']) if x)}", number_path(t)) for t in have]),
                 crumbs((tr("Numbers"), "/numbers"), (nm, subject_path(name)))) if have else None
    return shell(title[:110], desc[:300], subject_path(name), body, ld, image=f"/c/{slug(name)}/card.png")


# How the alternatives pages name what they list: subject type -> (title, description, table heading for the name)
ALT_TEXT = {"listed": ("{name} alternatives: {n} companies like {name}, compared | Tally", "Companies like {name}, nearest in size first: {list}. Compared on {figures}, each with its history and source.", "Company"),
            "private": ("{name} alternatives: {n} companies like {name}, compared | Tally", "Companies like {name}, nearest in size first: {list}. Compared on {figures}, each with its history and source.", "Company"),
            "project": ("{name} alternatives: {n} projects like {name}, compared | Tally", "Open-source projects like {name}, nearest in size first: {list}. Compared on {figures}, each with its history and source.", "Project"),
            "model": ("{name} alternatives: {n} model makers like {name}, compared | Tally", "AI model makers like {name}, nearest in size first: {list}. Compared on {figures}, each with its history and source.", "Model maker")}
ALT_SAY = {"market capitalization": "market value", "latest valuation": "valuation", "valuation at ipo": "valuation at IPO",
           "hugging face downloads, monthly": "Hugging Face downloads, monthly", "hugging face likes": "Hugging Face likes"}  # a figure's name in the opening sentence


def alternatives_page(name, alt, cat, info=None):
    """The subjects like this one, nearest in size first: one sentence answering "alternatives to X" from the data, a table
    of the figures most of them share (each value opening its number), and each pair's comparison page. alt: one entry of
    main._alternatives(); cat: main._catalog(), for each value as shown."""
    import main
    t = alt["type"]
    title_t, desc_t, who = ALT_TEXT[t]
    heads = {k: i18n.term("Market value" if k == "value" and t == "listed" else main.ALT_COLS[k][0]) for k in alt["cols"]}

    def shown(n, k):
        """(value as shown, address it opens, the figure's name) for a cell, or None."""
        c = alt["cells"].get(n, {}).get(k)
        if not c:
            return None
        mid, v = c
        if mid is None:  # a model maker's sum over its models: its own page lists them
            return fmt(v, "")[0], subject_path(n), main.ALT_COLS[k][1][0]
        r = cat.get(mid)
        return (r[2] if r and r[2] else fmt(v, "")[0]), number_path({"id": mid}), (r[1] if r else main.ALT_COLS[k][1][0])

    def said(n):
        got = shown(n, alt["by"].get(n)) if alt["by"].get(n) else None
        if not got:
            return esc(n)
        txt, _, what_ = got
        v, _, u = txt.partition(" ")
        if u and u.lower().rstrip("s") in what_.lower():  # "33,341 GitHub stars", not "33,341 stars GitHub stars"
            txt = v
        return f"{esc(n)} ({esc(txt)} {esc(i18n.term(ALT_SAY.get(what_.lower(), what_)))})"
    sized = [b for b in alt["alts"] if alt["by"].get(b)][:3]
    lead = ""
    if sized:
        items = [said(b) for b in sized]
        joined = items[0] if len(items) == 1 else tr(", ").join(items[:-1]) + tr(" and ") + items[-1]
        lead = (tr("The closest alternative to {name} by size is {list}.", name=esc(name), list=joined) if len(items) == 1
                else tr("The closest alternatives to {name} by size are {list}.", name=esc(name), list=joined))
    rows = ""
    for n in [name] + alt["alts"]:
        tds = ""
        for k in alt["cols"]:
            got = shown(n, k)
            tds += f'<td class="v"><a href="{esc(got[1])}" title="{esc(i18n.term(got[2]))}">{esc(got[0])}</a></td>' if got else '<td class="v"><span style="color:#98a2b3">–</span></td>'
        vs = f'<a href="{versus_path(*sorted((name, n), key=slug))}">{esc(tr("{a} vs {b}", a=name, b=n))}</a>' if n != name else ""
        rows += (f'<tr{" class=me" if n == name else ""}><td>{logo_img(n, 20)}<a href="{subject_path(n)}">{esc(n)}</a></td>{tds}<td>{vs}</td></tr>')
    head = f'<th>{esc(tr(who))}</th>' + "".join(f'<th class="v">{esc(heads[k])}</th>' for k in alt["cols"]) + f'<th>{esc(tr("Compare"))}</th>'
    css = ("<style>.alt-t{border-collapse:collapse;width:100%;font-size:15px}.alt-t td,.alt-t th{text-align:left;padding:9px 6px;border-bottom:1px solid var(--line);vertical-align:middle}"
           ".alt-t th{font:12px var(--mono);color:var(--mute);font-weight:400;text-transform:uppercase;letter-spacing:.06em;white-space:nowrap}"
           ".alt-t td.v,.alt-t th.v{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}.alt-t td a{text-decoration:none}.alt-t td a:hover{text-decoration:underline}"
           ".alt-t tr.me td{background:#eef2ff;font-weight:600}</style>")
    n = len(alt["alts"])
    body = (f'<div class="crumb"><a href="/numbers">{esc(tr("Numbers"))}</a> / <a href="{subject_path(name)}">{esc(name)}</a> / {esc(tr("Alternatives"))}</div>'
            f'<h1 style="display:flex;align-items:center;gap:14px">{logo_img(name, 40)}{esc(tr("Alternatives to {name}", name=name))}</h1>{type_header(name, info)}'
            + (f'<p style="font-size:17px;margin:10px 0 6px">{lead}</p>' if lead else "")
            + f'<p class="q">{esc(tr("Nearest in size first, on the figures most of them have. Each value opens its number, with its history and its source."))}</p>'
            f'<div style="overflow-x:auto;margin-top:14px"><table class="alt-t"><tr>{head}</tr>{rows}</table></div>'
            f'<div class="cta"><a class="btn ghost" href="{subject_path(name)}">{esc(tr("{name} in numbers", name=name))}</a><a class="btn ghost" href="/{HUB_OF.get(t, "companies")}">{esc(tr(dict(HUB_NAV).get(HUB_OF.get(t, "companies"), "Companies")))}</a></div>')
    low = lambda h: h[:1].lower() + h[1:] if i18n.lang() == i18n.DEFAULT and not h[1:2].isupper() and not h.startswith("npm") else h  # "revenue", but "GitHub stars", "PyPI weekly"
    figures = tr("; ").join(low(heads[k]) for k in alt["cols"])
    title = tr(title_t, name=name, n=n)
    desc = tr(desc_t, name=name, list=tr(", ").join(alt["alts"][:6]), figures=figures or tr("their figures"))
    path = f"{subject_path(name)}/alternatives"
    ld = ld_json(item_list(tr("Alternatives to {name}", name=name), [(b, subject_path(b)) for b in alt["alts"]]),
                 crumbs((tr("Numbers"), "/numbers"), (name, subject_path(name)), (tr("Alternatives"), path)))
    return shell(title[:120], desc[:300], path, css + body, ld, image=f"/c/{slug(name)}/card.png")


# What each hub page is called and how its figures read: (heading, title, description, the noun for one row, money columns, percent columns)
HUB_TEXT = {"companies": ("Companies", "Companies by revenue, valuation and more", "Listed and private companies side by side: revenue, net income and total assets from SEC filings, valuations and funding from research. Sort by any column.",
                          "company", ("revenue", "income", "assets", "valuation", "funding"), ()),
            "countries": ("Countries", "Countries by GDP, population and more", "Every country the World Bank reports on: GDP, population, GDP per capita, growth, inflation and unemployment. Sort by any column.",
                          "country", ("gdp", "per-capita"), ("growth", "inflation", "unemployment")),
            "states": ("US states", "US states by population, GDP, income and more", "The 50 states and the District of Columbia, from the agencies that publish them: population (Census), real GDP and per capita income (BEA), median household income (Census) and unemployment (BLS), and house prices (FHFA). Sort by any column.",
                       "state", ("gdp", "income", "household"), ("unemployment",)),
            "projects": ("Open-source projects", "Open-source projects by GitHub stars, downloads and more", "Open-source projects by GitHub stars and weekly downloads from npm, PyPI and crates.io, and Docker Hub pulls. Sort by any column.",
                         "project", (), ()),
            "models": ("AI models", "AI model makers by Hugging Face downloads and likes", "The organisations publishing AI models on Hugging Face: downloads over the last 30 days and likes, summed over their models. Sort by any column.",
                       "model maker", (), ())}
HUB_NAV = (("companies", "Companies"), ("countries", "Countries"), ("states", "US states"), ("projects", "Projects"), ("models", "AI models"))


def hub_query(hub, sort="", page=1):
    q = "&".join(f"{k}={v}" for k, v in (("sort", sort), ("page", page if page > 1 else "")) if v)
    return f"/{hub}" + ("?" + q if q else "")


def hub_page(hub, cols, rows, sort, page, pages, total, rankings=()):
    """One kind of subject as a sortable table: name, what places it, its headline figures; each column heading orders by it.
    rows: (subject, taxonomy info, {column: value}). rankings: (figure, ranking address), for the ranking pages behind the columns."""
    import taxonomy as tx
    heading, title, desc, noun, money, pct = HUB_TEXT[hub]
    heading, title, desc = tr(heading), tr(title), tr(desc)
    default = cols[0][0]

    def show(key, v):
        if v is None:
            return '<span style="color:#98a2b3">–</span>'
        if key in pct:
            return f"{v:.1f}%"
        txt, _ = fmt(round(v) if abs(v) >= 1000 else v, "USD" if key in money else "")  # $60,496, not $60,496.44
        return esc(txt)

    def place(name, info):
        info = info or {}
        if info.get("type") == "listed":
            bits = [info.get("ticker"), info.get("industry")]
        elif info.get("type") == "country":
            bits = [info.get("iso")]
        elif info.get("type") == "state":
            bits = [info.get("code")]
        elif info.get("type") in ("project", "model"):
            bits = [info.get("repo") or info.get("registry")]
            bits = [b for b in bits if b != name]  # a model maker's organisation is usually its name already
        else:
            bits = []
        return " · ".join([i18n.term(tx.TYPE_SHORT.get(info.get("type"), ""))] * (hub == "companies") + [b for b in bits if b])

    head = (f'<th><a href="{esc(hub_query(hub, "name"))}"{" class=on" if sort == "name" else ""}>{esc(tr("Name"))}</a></th><th></th>'
            + "".join(f'<th class="v"><a href="{esc(hub_query(hub, "" if k == default else k))}"{" class=on" if sort == k else ""}>{esc(i18n.term(h))}{" ↓" if sort == k else ""}</a></th>' for k, h, _, _ in cols))
    trs = "".join(f'<tr><td><a href="{subject_path(n)}">{esc(i18n.place(n))}</a></td><td class="ty">{esc(place(n, info))}</td>'
                  + "".join(f'<td class="v">{show(k, v.get(k))}</td>' for k, _, _, _ in cols) + "</tr>" for n, info, v in rows)
    pager = ""
    if pages > 1:
        pager = ('<p class="meta">' + (f'<a href="{esc(hub_query(hub, "" if sort == default else sort, page - 1))}" rel="prev">{esc(tr("← Previous"))}</a> · ' if page > 1 else "")
                 + esc(tr("Page {page} of {pages}", page=page, pages=pages)) + (f' · <a href="{esc(hub_query(hub, "" if sort == default else sort, page + 1))}" rel="next">{esc(tr("Next →"))}</a>' if page < pages else "") + "</p>")
    others = " · ".join(f'<a href="/{k}">{esc(tr(label))}</a>' for k, label in HUB_NAV if k != hub)
    ranks = (f'<p class="meta">{esc(tr("Rankings:"))} ' + " · ".join(f'<a href="{esc(u)}">{esc(i18n.term(f))}</a>' for f, u in rankings) + "</p>") if rankings else ""
    css = ("<style>.hub-t{border-collapse:collapse;width:100%;font-size:15px}.hub-t td,.hub-t th{text-align:left;padding:8px 6px;border-bottom:1px solid var(--line);vertical-align:baseline}"
           ".hub-t th{font:12px var(--mono);color:var(--mute);font-weight:400;text-transform:uppercase;letter-spacing:.06em;white-space:nowrap}.hub-t th a{text-decoration:none;color:inherit}"
           ".hub-t th a.on{color:var(--ink);font-weight:600}.hub-t td.v,.hub-t th.v{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}"
           ".hub-t td.ty{font:12px var(--mono);color:var(--mute)}.hub-t td a{text-decoration:none}.hub-t td a:hover{text-decoration:underline}</style>")
    label = i18n.term(next(h for k, h, _, _ in cols if k == sort)) if sort != "name" else tr("name")
    body = (f'<div class="crumb"><a href="/numbers">{esc(tr("Numbers"))}</a> / {esc(heading)}</div><h1 style="margin-top:6px">{esc(heading)}</h1>'
            f'<p class="q">{esc(desc)} {esc(tr("{n} in all, each linking to every number Tally keeps about it.", n=f"{total:,}"))}</p>{ranks}'
            f'<p class="meta">{esc(tr("Also:"))} {others} · <a href="/numbers">{esc(tr("every number"))}</a></p>'
            f'<div style="overflow-x:auto;margin-top:14px"><table class="hub-t"><tr>{head}</tr>{trs}</table></div>{pager}')
    ordered = (tr(" (by {label}, page {page})", label=label.lower(), page=page) if page > 1 else tr(" (by {label})", label=label.lower())) if sort != default or page > 1 else ""
    ld = ld_json(item_list(title, [(i18n.place(n), subject_path(n)) for n, _, _ in rows]), crumbs((tr("Numbers"), "/numbers"), (heading, f"/{hub}")))
    return shell(tr("{title} | Tally", title=title + ordered), desc[:300], hub_query(hub, "" if sort == default else sort, page), css + body, ld)


def numbers_query(type="", cat="", page=1):
    """The address of a view of the catalog: /numbers?type=country&cat=economy&page=2, with only what is set."""
    q = "&".join(f"{k}={v}" for k, v in (("type", type), ("cat", cat), ("page", page if page > 1 else "")) if v)
    return "/numbers" + ("?" + q if q else "")


def _day(d):
    try:
        return i18n.date(datetime.strptime(d, "%Y-%m-%d"), "short")
    except (TypeError, ValueError):
        return ""


def numbers_page(rows, type, cat, counts, page, pages, total, subjects=None):
    """The catalog, filtered by what its subjects are and what its numbers measure, as a table: Subject · Type · Number · Value · As of.
    rows: (id, path, subject, what it measures, value as shown, day, charted, value). counts: {(type, category): numbers}.
    subjects: (subject, numbers, with a history), for the whole catalog's first page."""
    import taxonomy as tx
    by_type = {}
    for (t, c), n in counts.items():
        by_type[t] = by_type.get(t, 0) + n
    cats = {}  # the categories within the chosen type
    for (t, c), n in counts.items():
        if not type or t == type:
            cats[c] = cats.get(c, 0) + n
    chip = lambda on, href, label, n: f'<a class="flt{" on" if on else ""}" href="{esc(href)}">{esc(label)} <span>{n:,}</span></a>'
    types = chip(not type, numbers_query("", cat), tr("Everything"), sum(counts.get((t, cat), 0) for t in by_type) if cat else sum(by_type.values()))
    types += "".join(chip(type == k, numbers_query(k, cat), i18n.cap(i18n.term(plural)), counts.get((k, cat), 0) if cat else by_type[k])
                     for k, _, _, plural in tx.TYPES if by_type.get(k) and (not cat or counts.get((k, cat))))
    measures = chip(not cat, numbers_query(type, ""), tr("All figures"), sum(cats.values()))
    measures += "".join(chip(cat == k, numbers_query(type, k), i18n.term(label), cats[k]) for k, label in tx.CATEGORIES if cats.get(k))
    tlabel = i18n.term(next((plural for k, _, _, plural in tx.TYPES if k == type), ""))
    clabel = i18n.term(tx.CATEGORY_LABEL.get(cat, ""))
    n = f"{total:,}"
    if type and cat:
        heading, lede = tr("{type}: {cat}", type=i18n.cap(tlabel), cat=clabel.lower()), tr("{n} {cat} figures about {type}", n=n, cat=clabel.lower(), type=tlabel)
    elif type:
        heading, lede = i18n.cap(tlabel), tr("{n} numbers about {type}", n=n, type=tlabel)
    elif cat:
        heading, lede = clabel, tr("{n} {cat} figures", n=n, cat=clabel.lower())
    else:
        heading, lede = tr("The catalog"), tr("{n} numbers about companies, countries, open-source projects, AI models, accelerators, sectors and investors", n=n)
    trs = "".join(f'<tr><td><a href="{subject_path(sub)}">{esc(i18n.place(sub))}</a></td><td class="ty">{esc(i18n.term(tx.TYPE_SHORT.get((tx.of(sub) or {}).get("type"), "")))}</td>'
                  f'<td><a href="{esc(path)}">{esc(i18n.term(what_))}</a></td><td class="v">{esc(i18n.value_text(val)) if val else "<span style=color:#98a2b3>" + esc(tr("no value yet")) + "</span>"}</td><td class="d">{esc(_day(d))}</td></tr>'
                  for _, path, sub, what_, val, d, *_ in rows)
    pager = ""
    if pages > 1:
        pager = ('<p class="meta pager">' + (f'<a href="{esc(numbers_query(type, cat, page - 1))}" rel="prev">{esc(tr("← Previous"))}</a> · ' if page > 1 else "")
                 + esc(tr("Page {page} of {pages}", page=page, pages=pages)) + (f' · <a href="{esc(numbers_query(type, cat, page + 1))}" rel="next">{esc(tr("Next →"))}</a>' if page < pages else "") + "</p>")
    css = ("<style>.flts{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0 0}.flt{font-size:14px;padding:5px 11px;border:1px solid var(--line);border-radius:999px;text-decoration:none;background:var(--card)}"
           ".flt span{font:12px var(--mono);color:var(--mute)}.flt.on{background:var(--ink);color:#fff;border-color:var(--ink)}.flt.on span{color:#c8ccd4}.flt:hover{border-color:var(--accent)}"
           ".flabel{font:12px var(--mono);color:var(--mute);text-transform:uppercase;letter-spacing:.06em;margin:16px 0 0}"
           ".cat-t td.v,.cat-t th.v{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}.cat-t td.d{white-space:nowrap;color:var(--mute);font-size:14px}"
           ".cat-t{border-collapse:collapse;width:100%;font-size:15px}.cat-t td,.cat-t th{text-align:left;padding:8px 6px;border-bottom:1px solid var(--line);vertical-align:baseline}"
           ".cat-t th{font:12px var(--mono);color:var(--mute);font-weight:400;text-transform:uppercase;letter-spacing:.06em}.cat-t td.ty{font:12px var(--mono);color:var(--mute);white-space:nowrap}.cat-t td a{text-decoration:none}.cat-t td a:hover{text-decoration:underline}.pager{margin-top:14px}</style>")
    th = "".join(f'<th{cls}>{esc(tr(h))}</th>' for h, cls in (("Subject", ""), ("Type", ""), ("Number", ""), ("Value", ' class="v"'), ("As of", "")))
    body = (f'<div class="crumb"><a href="/numbers">{esc(tr("Numbers"))}</a>{" / " + esc(heading) if type or cat else ""}</div><h1 style="margin-top:6px">{esc(heading)}</h1>'
            f'<p class="q">{esc(tr("{lede}. Each opens to its history and the page every value was read from.", lede=lede))}</p>'
            f'<p class="flabel">{esc(tr("What it is about"))}</p><div class="flts">{types}</div><p class="flabel">{esc(tr("What it measures"))}</p><div class="flts">{measures}</div>'
            f'<div style="overflow-x:auto;margin-top:18px"><table class="cat-t"><tr>{th}</tr>{trs}</table></div>{pager}')
    if subjects:
        link = lambda n, c, h: f'<a href="{subject_path(n)}">{esc(i18n.place(n))} <span style="color:#667085;font:12px var(--mono)">{h if h else c}</span></a>'
        have, new = [g for g in subjects if g[2]], [g for g in subjects if not g[2]]
        body += (f'<h2>{esc(tr("Every subject"))}</h2><p class="q" style="margin:0 0 10px">{esc(tr("The count beside each name is how many of its numbers have a history to chart."))}</p><div class="cols">' + "".join(link(*g) for g in have) + "</div>"
                 + (f'<h2>{esc(tr("Building history"))}</h2><p class="q" style="margin:0 0 10px">{esc(tr("Read every day since they were added; no source keeps their past, so their charts start here."))}</p><div class="cols">{"".join(link(*g) for g in new)}</div>' if new else ""))
    paged = tr(" (page {page})", page=page) if page > 1 else ""
    if type and cat:
        title = tr("{cat} of {type}: {n} numbers with their history and source", cat=clabel, type=tlabel, n=n) + paged + " | Tally"
        desc = tr("{lede}, each with its history and its source, kept current on Tally.", lede=lede)
    elif type or cat:
        title = tr("{heading}: {n} numbers with their history and source", heading=heading, n=n) + paged + " | Tally"
        desc = tr("{lede}, each with its history and its source, kept current on Tally.", lede=lede)
    else:
        title = tr("The catalog: numbers with their history and source") + paged + " | Tally"
        desc = tr("Numbers about companies, countries, open-source projects, AI models, accelerators, sectors and investors, each with its history and its source: financials, funding, prices, stars, downloads, hiring, the economy.")
    ld = ld_json(crumbs((tr("Numbers"), "/numbers"), *([(heading, numbers_query(type, cat))] if type or cat else [])))
    return shell(title, desc[:300], numbers_query(type, cat, page), css + body, ld)


def board_page(token, tiles):
    have = [t for t in tiles if t["value"] is not None]
    names = []
    for t in tiles:
        n = t["title"].split(" · ")[0]
        if n not in names:
            names.append(n)
    title = f"A Tally board: {', '.join(names[:4])}{' and more' if len(names) > 4 else ''} | Tally"
    desc = f"{len(tiles)} live numbers about {', '.join(names[:6])}. Funding, hiring and launches, each with its source."
    body = (f'<div class="crumb">Shared board</div><h1>{esc(", ".join(names[:3]))}{" and more" if len(names) > 3 else ""}</h1>'
            f'<p class="q">{len(tiles)} numbers, {len(have)} with a value today. Each opens to its evidence and history.</p><div class="grid">{"".join(tile_link(t) for t in tiles)}</div>'
            f'<div class="cta"><a class="btn" href="/app?copy={esc(token)}">Copy this board</a><a class="btn ghost" href="/app?setup=1">Build my own</a></div>')
    return shell(title[:110], desc[:300], f"/b/{token}", body).replace('<meta name="twitter:card"', '<meta name="robots" content="noindex"><meta name="twitter:card"', 1)


def render_recipe(body):
    """A recipe's plain text as HTML: '## Heading' lines, '- ' lists, bare links."""
    out, in_list = [], False
    link = lambda t: re.sub(r"(https://[^\s<)\]]+)", r'<a href="\1" rel="nofollow noopener">\1</a>', t)
    for line in (body or "").splitlines():
        h = re.match(r"^##\s+(.+)$", line)
        li = re.match(r"^\s*[-*]\s+(.+)$", line)
        if in_list and not li:
            out.append("</ul>")
            in_list = False
        if h:
            out.append(f"<h3>{esc(h.group(1))}</h3>")
        elif li:
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{link(esc(li.group(1)))}</li>")
        elif line.strip():
            out.append(f"<p>{link(esc(line))}</p>")
    if in_list:
        out.append("</ul>")
    return "".join(out)


def who(author):
    import hashlib
    return "Tally" if author in (None, "tally", "system") else "contributor " + hashlib.sha256(author.encode()).hexdigest()[:4]


def made_by(row):
    """How a recipe version came to be: every search and page the agent used, and each check the result had to pass."""
    import json
    try:
        t = json.loads(row.get("trial_json") or "{}")
    except ValueError:
        return ""
    steps = [s for s in t.get("steps") or [] if s.get("tool") in ("search", "fetch", "get_json")]
    if not steps and not t.get("checks"):
        return ""
    def line(s):
        if s["tool"] == "search":
            return f'Searched the web: “{esc(s["arg"])}”'
        host = re.sub(r"^https?://(www\.)?", "", s["arg"])[:70]
        return f'{"Read data from" if s["tool"] == "get_json" else "Read"} <a href="{esc(s["arg"])}" rel="nofollow noopener">{esc(host)}</a>'
    checks = "".join(f'<li class="chk">{"✓" if c["ok"] else "✗"} {esc(c["name"])}{" · " + esc(c["detail"]) if c.get("detail") else ""}</li>' for c in t.get("checks") or [])
    return (f'<details class="card" style="margin-top:12px" id="how" {"open" if t.get("created") else ""}><summary style="cursor:pointer;font-weight:600">How this version was produced: '
            f'{len(steps)} steps by an agent, {len(t.get("checks") or [])} checks</summary><ol class="steps" style="margin-top:10px">{"".join(f"<li>{line(s)}</li>" for s in steps)}{checks}</ol>'
            + (f'<p class="meta">Agent\'s note: {esc(t["notes"])}</p>' if t.get("notes") else "") + (f'<p class="meta">Model: {esc(t["model"])}</p>' if t.get("model") else "") + "</details>")


def recipe_page(m, t, live, hist, editable):
    txt, unit = fmt(t["value"], t["unit"])
    rows = ""
    for r in hist:
        st = {"live": '<b style="color:#0a8f5b">live</b>', "superseded": "adopted earlier", "rejected": '<span style="color:#d92d20">not adopted</span>'}[r["status"]]
        if publication.pending(m["id"]) and r["status"] == "live":
            st = "retained · Pending verification"
        restore = f' · <a href="#" class="rv" data-v="{r["version"]}">restore</a>' if r["status"] == "superseded" and not publication.pending(m["id"]) else ""
        why = ""
        if r["status"] == "rejected" and r.get("trial_json"):
            import json
            try:
                bad = [c for c in json.loads(r["trial_json"]).get("checks", []) if not c["ok"]]
                why = f' <span style="color:#667085">({esc(bad[0]["name"].lower())}: failed)</span>' if bad else ""
            except ValueError:
                pass
        rows += f'<li><span style="font:inherit;color:inherit;white-space:normal"><b>v{r["version"]}</b> · {st}{why} · {esc(r["note"] or "no note")}</span><span>{esc(who(r["author"]))} · {esc(when(r["created_at"]) or "")}{restore}</span></li>'
    form = (f'<h2>Improve this recipe</h2><p class="q" style="margin:0 0 10px">Edit the text and press the button. An agent follows your version once; if the value it gets can be read in the source and '
            f'is not an unexplained jump, your version goes live straight away. Otherwise it is kept in the history as not adopted, with the reason.</p>'
            f'<div id="signin" class="card" hidden><p style="margin:0 0 10px">Sign in to improve this recipe. A free account can try three changes a day.</p><a class="btn" href="/app">Sign in</a></div>'
            f'<form id="edit" hidden><textarea id="body" rows="18" spellcheck="false">{esc(live["body"])}</textarea>'
            f'<input id="note" placeholder="What did you change, and why? (one line)" maxlength="200">'
            f'<div class="cta" style="margin-top:10px"><button class="btn" id="go">Try it and publish</button><span class="meta" id="left"></span></div></form><div id="result"></div>'
            ) if editable else ('<h2>Improve this recipe</h2><p class="q">This number is read straight from a public API by a few lines of code, so its recipe is changed in the '
                                '<a href="https://github.com/verkyyi/tally/blob/main/free_sources.py">source repository</a>, not here.</p>')
    js = """<script>
const $=s=>document.querySelector(s), esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c])), MID=%d;
const num=v=>v==null?"no value":Number(v).toLocaleString("en-US",{maximumFractionDigits:2});
(async()=>{ if(!$("#edit")) return; const me=await (await fetch("/api/me")).json();
  if(!me.user){$("#signin").hidden=false; return} $("#edit").hidden=false;
  const st=await (await fetch("/api/recipes/"+MID)).json(); $("#left").textContent=st.left+" trial"+(st.left==1?"":"s")+" left today";
  $("#edit").onsubmit=async ev=>{ev.preventDefault(); $("#go").disabled=true; $("#go").textContent="The agent is following your recipe…";
    $("#result").innerHTML='<p class="meta">This takes up to a minute. Keep the page open.</p>';
    try{ const r=await fetch("/api/recipes/"+MID,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({body:$("#body").value,note:$("#note").value})}), j=await r.json();
      if(!r.ok) throw new Error(j.detail||"The trial could not run");
      $("#result").innerHTML=`<div class="card" style="margin-top:14px"><b style="font-size:18px;color:${j.adopted?"#0a8f5b":"#d92d20"}">${j.adopted?"Adopted: version "+j.version+" is live.":"Not adopted. Your version is saved in the history."}</b>
        <ul class="rows" style="margin-top:10px">${j.checks.map(c=>`<li><span style="font:inherit;color:inherit;white-space:normal">${c.ok?"✓":"✗"} ${esc(c.name)}${c.detail?` <span style="color:#667085">${esc(c.detail)}</span>`:""}</span></li>`).join("")}</ul>
        <p class="meta">Before: ${num(j.old.value)} · With your recipe: ${num(j.new.value)}${j.history_points?" · "+j.history_points+" past points added":""}</p>
        ${j.new.quote?`<blockquote>${esc(j.new.quote)}</blockquote>`:""}${j.new.url?`<p class="meta">Read from <a href="${esc(j.new.url)}" rel="nofollow noopener">${esc(j.new.url)}</a></p>`:""}
        ${j.notes?`<p class="meta">Agent's note: ${esc(j.notes)}</p>`:""}${j.steps?`<p class="meta">Steps: ${j.steps.map(s=>esc(s.tool+" "+s.arg)).join(" → ")}</p>`:""}
        ${j.adopted?'<p style="margin:10px 0 0"><a class="btn ghost" href="">Reload the page</a></p>':""}</div>`;
    }catch(e){ $("#result").innerHTML=`<p class="meta" style="color:#d92d20">${esc(e.message)}</p>` }
    $("#go").disabled=false; $("#go").textContent="Try it and publish" } })();
document.addEventListener("click",async ev=>{const a=ev.target.closest(".rv"); if(!a) return; ev.preventDefault();
  const r=await fetch("/api/recipes/"+MID+"/revert",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({version:+a.dataset.v})}), j=await r.json();
  if(r.ok) location.reload(); else {const p=document.createElement("p"); p.className="meta"; p.style.color="#d92d20"; p.textContent=j.detail||"Sign in to restore a version."; a.closest("ul").after(p)} });
</script>""" % m["id"]
    if publication.pending(m["id"]):
        form = '<p class="q">Pending verification. This retained recipe and its trial are historical evidence, not a verified current reading. Recipe publication is paused during review.</p>'
    body = (f'<div class="crumb"><a href="/numbers">Numbers</a> / <a href="{number_path(m)}">{esc(m["title"])}</a> / Recipe</div><h1>Recipe: {esc(m["title"])}</h1>'
            f'<p class="q">{esc(m["question"])} Today: <b>{esc(txt or t.get("publication_label", "no value yet"))}{" " + esc(unit) if unit and txt else ""}</b>. This is version {live["version"]}.</p>'
            f'<div class="card recipe">{render_recipe(live["body"])}</div>{made_by(live)}{form}'
            f'<h2>Versions</h2><ul class="rows">{rows}</ul>'
            f'<div class="cta"><a class="btn ghost" href="{number_path(m)}">Back to the number</a></div>{js}')
    css = ("<style>.recipe h3{font-size:13px;font-family:var(--mono);text-transform:uppercase;letter-spacing:.08em;color:var(--accent);margin:18px 0 4px}.recipe h3:first-child{margin-top:0}"
           ".recipe p,.recipe li{margin:4px 0;color:#344054}.recipe ul{margin:4px 0;padding-left:20px}"
           "#body{width:100%;font:13px/1.55 var(--mono);padding:12px 14px;border:1px solid var(--line);border-radius:12px;background:#fff;color:inherit;resize:vertical}"
           "#note{width:100%;margin-top:8px;padding:10px 12px;border:1px solid var(--line);border-radius:9px;font:inherit;background:#fff}button.btn{border:0;cursor:pointer;font:600 16px var(--display)}button.btn:disabled{opacity:.6;cursor:wait}</style>")
    return shell(f"Recipe for {m['title']}: how the number is obtained | Tally", f"How Tally obtains {m['title']}: the source, how it is read, how its history is rebuilt and what makes a reading invalid. Open to read, and to improve by anyone signed in.",
                 f"/n/{m['id']}/recipe", css + body)


_groups = {"key": None, "g": {}, "checked": 0.0}
_groups_lock = threading.Lock()  # one rebuild at a time: at a minute's turn every request thread used to rebuild it at once


def groups():
    """{subject: [number ids]}. Asked for several times by every page: built again only when the numbers change
    (db.catalog_sig), by one thread while the others serve the copy in hand."""
    def copy():
        return {k: list(v) for k, v in _groups["g"].items()}
    key = db.catalog_sig()
    if _groups["key"] == key:
        return copy()
    have = _groups["key"] is not None and _groups["key"][0] == db.DB_PATH
    if have and not _groups_lock.acquire(blocking=False):
        return copy()  # another thread is building it
    if not have:
        _groups_lock.acquire()  # nothing to serve yet: wait for the one build
    try:
        if _groups["key"] != key:
            g = {}
            for m in db.q(f"SELECT id, title, company FROM metrics WHERE NOT ({core.FOLDED}) ORDER BY id"):
                g.setdefault(subject(m), []).append(m["id"])
            _groups.update(key=key, g=g)
    finally:
        _groups_lock.release()
    return copy()
    if have and not _groups_lock.acquire(blocking=False):
        return copy()  # another thread is looking
    if not have:
        _groups_lock.acquire()  # nothing to serve yet: wait for the one build
    try:
        if _groups["key"] is not None and _groups["key"][0] == db.DB_PATH and time.time() - _groups["checked"] < 5:
            return copy()
        sig = db.one("SELECT COUNT(*) n, MAX(id) top FROM metrics")
        _groups["checked"] = time.time()
        key = (db.DB_PATH, sig["n"], sig["top"], int(time.time() // 60))
        if _groups["key"] != key:
            g = {}
            for m in db.q(f"SELECT id, title, company FROM metrics WHERE NOT ({core.FOLDED}) ORDER BY id"):
                g.setdefault(subject(m), []).append(m["id"])
            _groups.update(key=key, g=g)
    finally:
        _groups_lock.release()
    return copy()
