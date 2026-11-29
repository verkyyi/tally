# Tally revenue research: where money could come from, and in what order

*Researched 2026-11-29. Market figures are cited `[n]` (appendix). **(est.)** marks third-party estimates, such as Similarweb or Vendr numbers and blog RPM surveys. Prices change often, so re-check a figure before quoting it to anyone outside the project. This is not legal advice.*

## 0. Starting point

- **Asset:** about 62k numbers, each with a dated history and a source per point. Coverage: SEC XBRL financials for about 3,000 US filers since 2009; private-company valuations and funding (about 3k numbers, which are the hard-to-get part); World Bank indicators for 217 countries; FRED US macro and state series; and GitHub, npm, PyPI, crates, Docker and Hugging Face adoption.
- **Distribution:** site pages, `/n/<id>.json|csv|md`, bulk `numbers.csv` and `history.csv`, a free keyless MCP server at `/mcp`, and free embeds and badges. Tally's own compilation is published under **CC BY 4.0** (`llms.txt`).
- **Already built for money:**
  - Stripe Checkout and a **Pro plan at $19/mo**, with more creates per day, Check now, continuing a research request, and alerts by email or Slack/Discord webhook (`main.py`).
  - A public research-request queue: 60 a day site-wide, free.
  - Whether anyone has paid yet is **unknown**. Check Stripe.
- **Traffic:** about 100 real Google visits a day (about 3k a month) and about 60 assistant fetches a day. Search Console impressions grew about 5× in a week. For the estimates below I assume **1.5 pageviews per visit**, so about 4.5k pageviews a month today. Assistant fetches see no ads and pay nothing.
- **Growth plan:** `doc/growth-1000x.md` is a Macrotrends / CompaniesMarketCap-style SEO plan, aiming at 180k visits a day in 9–12 months. That would be roughly 5M visits and about 8M pageviews a month. For scale, CompaniesMarketCap gets about 2.8M visits a month (est.) [13], and Stock Analysis reports 8.1M visits and 38M pageviews a month [10].

## 1. Licensing: what Tally may sell, by source

This gates everything below, because ads on pages, a paid API, bulk sales and AI-training licences are all commercial uses.

| Source | Terms | Pages with ads | Paid API / bulk / AI licence |
|---|---|---|---|
| SEC EDGAR | US government work, "may be copied or further distributed" [L1]; 10 requests/s and a declared User-Agent [L2]; no SEC seal or "EDGAR" trademark | ✅ | ✅ |
| World Bank WDI | CC BY 4.0 "for any purpose, including commercial use" [L3], but some series carry other licences (e.g. CC BY-NC CO₂). The general terms bar using *the APIs* for commercial uses [L4]. | ✅ | ✅ for CC BY series. Check each series' licence field, and take resold data from the bulk files, not the API. |
| **FRED** | Site terms forbid commercial use without written consent and forbid incorporating FRED content "in any database" [L5]. The API requires a "not endorsed" notice [L6]. | ⚠️ | ❌ **through FRED.** The underlying BLS, BEA, Census, FHFA, Treasury and Fed Board series are public domain, so **re-source them from the agencies.** |
| Freddie Mac (MORTGAGE30US) | Copyrighted. Free licence for showing auto-updated data *on your website*; otherwise no resale without written consent [L7]. | ✅ | ❌ without permission |
| GitHub | Acceptable Use Policy: no "sell, resell or exploit any portion of the Service" without written permission [L8][L9] | ✅ (facts, with a link) | ⚠️ grey area for a paid feed of GitHub stats |
| npm | Commercial use allowed; under 5M requests a month; "not a general purpose database" [L10] | ✅ | ⚠️ low risk |
| PyPI (BigQuery) | CC BY 4.0 [L11] | ✅ | ✅ if sourced from BigQuery |
| crates.io | 1 request/s; daily dump; no stated data licence [L12] | ✅ | ⚠️ low risk (facts) |
| Docker Hub | "Internal purposes"; no mirroring "for an unauthorized commercial service"; no training of competing AI [L13] | ✅ probably | ❌ |
| Hugging Face | No clause on API metadata; no relicensing of "proprietary materials" [L14] | ✅ | ⚠️ |
| News-sourced valuations | Facts aren't copyrightable (*Feist*) [L15]. Tally's selection is its own; quotes must stay short. | ✅ | ✅ for the compiled facts and links, never article text |

**Two consequences:**

1. **Fix FRED before charging for anything.** Re-source the roughly 26 national and 357 state FRED series from BLS, BEA, Census, FHFA and Treasury directly, and keep only MORTGAGE30US on pages. Arguably this is needed even for today's free site, since the FRED terms bar storing FRED content in a database.
2. **CC BY limits what can be sold.** Tally's compilation is already licensed CC BY 4.0, so anyone may take it for free, including AI labs. That grant cannot be withdrawn for data already released. What Tally can still sell is *convenience and assurance*:
   - freshness, rate limits and an SLA;
   - bulk delivery;
   - research on request;
   - a licence to use Tally's compilation without attribution. Underlying CC BY sources such as the World Bank still need their own attribution.

## 2. Revenue sources, ranked

The ranking weighs expected revenue, time to first dollar and fit with the growth plan. Revenue is per month, at today's traffic and at 10×, 100× and 1000× of it, under stated assumptions.

| # | Source | Today | 10× | 100× | 1000× | First $ |
|---|---|---|---|---|---|---|
| 1 | Display ads on number and ranking pages | $30–90 | $0.5–1.5k | $5–15k | $45–135k | 2–4 wk |
| 2 | Paid API / MCP keys (commercial use, bulk, SLA) | $0–150 | $0.2–1k | $1–5k | $5–25k | 4–6 wk |
| 3 | Research on request (paid priority + Pro) | $0–300 | $0.3–1.5k | $1–5k | capped by labour | 1–2 wk |
| 4 | Pro watchlist and alerts (repositioned $19 plan) | $0–150 | $0.5–1.5k | $5–15k | $50–150k | live |
| 5 | Sponsorships and a weekly "what moved" newsletter | $0 | $0–300 | $1–4k | $10–30k | 3–6 mo |
| 6 | Bulk data / AI-data licensing and marketplaces | $0 | $0–300 | $0.3–2k | $1–8k | 3–9 mo |
| 7 | Paid embeds / white-label widgets | $0 | $0–100 | $0.2–1k | $1–5k | 2–3 mo |
| 8 | Pay-per-crawl / agent micropayments (x402) | $0 | $0 | $0–500 | uncertain | — |
| 9 | Enterprise data feeds / "PitchBook-lite" seats | $0 | $0 | $0–5k | $5–30k | 6–12 mo |

The 1000× column assumes the growth plan works, which `growth-1000x.md` itself says it can't guarantee. Today the realistic total from all sources is **tens to a few hundred dollars a month**. The 90-day goal is to learn *which* sources work, not to earn much.

### 1. Display ads

- **Who pays:** advertisers, via AdSense and later Raptive or Mediavine.
- **What for:** search visitors on high-intent pages, such as "Costco revenue 2024" or "countries ranked by GDP".
- **Market:**
  - Finance-content RPM (est.): AdSense $8–20, Ezoic $15–35, Mediavine $25–50, Raptive $30–60 per 1k pageviews [28].
  - Raptive now admits sites from **25k pageviews a month** [27]. Mediavine's main network needs about $5k a year in ad revenue, and its Journey programme needs 5k sessions a month [26].
  - Sanity check: CompaniesMarketCap, at about 2.8M visits a month, is estimated at about $815k a year from ads (est., low confidence) [13].
- **Has vs must build:** pages and SEO exist. Needs ad slots that leave the chart, value and source visible and keep Core Web Vitals, plus no ads on `/embed`, the API or MCP.
- **Estimate:** pageviews × $7–20 RPM on AdSense below 25k pageviews a month, then × $10–30 on a premium network. Both bands sit below finance-blog rates, because a reference-lookup audience reads one page and leaves.
- **Risks:**
  - Ads cheapen the product's "trust" signal.
  - The FRED terms (fix first).
  - The RPM band is soft: the survey sources are blogs.
  - Revenue appears only if the SEO plan does.

### 2. Paid API and MCP keys

- **Who pays:** developers, fintech and research apps, and teams building agents that want sourced numbers with provenance and stable quotas.
- **What for:** keys, higher rate limits, daily bulk diffs, an uptime commitment, commercial use without attribution, and possibly priority creation of new numbers.
- **Market:**

  | Vendor | Price | Ref |
  |---|---|---|
  | FMP | $19–99/mo annual, $29–139 monthly | [1] |
  | Massive (Polygon) Financials | $29/mo, personal use only | [2] |
  | Alpha Vantage | $49.99–249.99/mo | [3] |
  | EODHD fundamentals | $59.99/mo | [4] |
  | Tiingo | $30 personal, $50 internal commercial; redistribution quoted | [5] |
  | Sacra (private-company research, includes MCP + API) | $50/mo | [9] |
  | Crunchbase Pro (includes MCP) | $49–99/mo | [6] |
  | Search APIs agents use: Tavily, Exa, Brave | $4–16 per 1k calls | [23] |
  | Third-party paid MCP servers on Apify | $0.05–0.50 per call | [21] |

  Fewer than 5% of MCP servers are monetised (est.) [22].
- **Has vs must build:**
  - Has: the API, MCP, CSV exports and Stripe.
  - Must build: API keys and quotas (the free anonymous tier stays), metering, a pricing page and terms.
  - Price points to test: $29/mo developer and $199/mo commercial.
- **Estimate:**
  - Driven by developer reach (MCP registries, docs, GitHub), not Google visits.
  - Assumes 0–5 paying keys today, 5–25 at 10×, and so on.
- **Risks:**
  - SEC data is free at the source and FMP is cheap. The only defensible bits are the **private valuations, provenance, and point-in-time `?on=`**.
  - Paywalling MCP would cut off assistant citations, the growth channel. **Keep the free tier generous; charge for volume and terms.**
  - Licensing: only resell sources marked ✅ in §1.

### 3. Research on request

- **Who pays:** investors, analysts, journalists and founders who want a sourced history of a private company or metric that isn't on record.
- **Market:**
  - Upwork market researchers: median $38/hr; projects $250–750 basic, $2.5–5k+ comprehensive [32].
  - Sacra Pro is $350–500/mo and includes on-demand research [9].
- **Has:** the request flow, a research agent (`research/BRIEF.md`), evidence review, and Pro "continue research".
- **Must build:**
  - A paid lane: e.g. $49 for priority on one company's numbers within 48h, $199 for a bespoke metric set with history.
  - A Stripe one-off payment.
  - Delivery as a public page, which also creates SEO pages.
- **Estimate:** 0–5 paid requests a month today.
- **Risks:**
  - Search and LLM cost, plus operator review time, per request.
  - Refunds when "no value yet" is the honest answer. Price the *search*, not the result.

### 4. Pro: watchlist and alerts

- **Who pays:** people who track a set of companies, such as VCs, analysts and job-seekers.
- **Market:**

  | Product | Price | Ref |
  |---|---|---|
  | Visualping | $14–70/mo | [31] |
  | Stock Analysis Pro | $9.99/mo | [10] |
  | Koyfin Plus | $39/mo | [34] |
  | Seeking Alpha Premium | $299/yr | [33] |
  | Crunchbase Pro | $49–99/mo | [6] |

  Freemium-to-paid conversion is about 2.6% (First Page Sage) to 5.5% (ChartMogul) *of sign-ups* [18][19]. Seeking Alpha has about 200k paying subscribers on about 40M visits a month (est.) [33], which implies **well under 1% of visitors**.
- **Has:** the plan, Stripe and alerts.
- **Must build:**
  - Reposition from "create numbers" to "follow companies and get alerted when a valuation, round or filing lands". Alerts are the paid hook.
  - Sign-up prompts on number pages.
- **Estimate:** paying subscribers ≈ 0.1–0.3% of monthly visitors × $19 (assumption).
- **Risks:** weak intent from one-page search visitors; churn.

### 5. Sponsorships and newsletter

- **Market:**
  - Newsletter sponsorship CPM: median about $32; finance/B2B $85–115 (est., Paved data via a 3P site) [30].
  - Developer-audience display: EthicalAds charges advertisers $3.10–8 CPM [29].
  - Direct sponsors fit category pages ("AI valuations, sponsored by …").
- **Must build:** a list. The `what_moved_this_week` data already exists. Little revenue until there are 1–5k subscribers.

### 6. Bulk and AI-data licensing

- **Market:**
  - Large deals are for big unique corpora: Reddit's licensing revenue was $140M in 2025 [24]. Most deal prices are undisclosed [25].
  - Data-marketplace listings: median $1,400/mo for subscriptions [16]. AWS Data Exchange examples run $3.5k–96k a year, with a 3% fee [17].
- **For Tally:** realistic only as a "fresh feed + SLA + attribution waiver" sale of the private-company set. The CC BY grant means nobody needs to pay for a one-off copy.

### 7. Embeds

Free embeds earn backlinks; keep them free. For comparison, Datawrapper costs $21–39 per user per month (est.) [36], and TradingView widgets are free with branding. A paid tier without Tally branding would be small revenue.

### 8. Pay-per-crawl and agent payments

- **Market:**
  - Cloudflare Pay per Crawl: from about $0.001 per crawl, still in closed beta [20].
  - Stripe's agent payments: $0.01 minimum in USDC [37].
  - Microsoft's Publisher Content Marketplace is a pilot with no public prices [35]. Perplexity's Comet Plus pool is $42.5M [38].
- **For Tally:** Tally is on AWS, not Cloudflare. Charging crawlers would cut off the citations that bring visitors, and crawl-to-referral ratios are already 195:1 to 38,066:1 [20]. Revisit only once there is a working agent payment standard that buyers actually use.

### 9. Enterprise

- **Market:** PitchBook made $671.8M in 2025 [7] at about $5.9k per licensed user (est.) [7b]. CB Insights' median contract is about $47k a year (est.) [8].
- **For Tally:** needs coverage depth, sales and support that Tally lacks. Not a 90-day bet.

## 3. Recommended 90-day plan: three bets

**Day 0–14, prerequisite:**
- Re-source the FRED series from the agencies, and confine MORTGAGE30US to pages.
- Check each WDI series' licence.
- Exclude Docker Hub and Freddie Mac from bulk and API exports.
- Add a terms page that states the CC BY scope and the paid terms.
- Confirm whether Pro has ever been paid for.

| Bet | What | Cost | Measure | Continue if (by day 90) | Stop if |
|---|---|---|---|---|---|
| **A. Ads on high-intent pages** | AdSense on SEC number, ranking and country pages only, one slot below the chart. None on embeds, API or MCP. Apply to Raptive at 25k pageviews/mo. | ~2–3 days | RPM by page type; search click-through and indexing rate vs. pages without ads (A/B by page type); Core Web Vitals | RPM ≥ $5 and no drop in click-through or indexing | Click-through or indexing falls more than 10% on pages with ads |
| **B. Paid API/MCP keys** | Free stays (anonymous, rate-limited). $29 developer / $199 commercial with keys, quotas, daily bulk diff, attribution waiver for Tally's compilation, uptime commitment. List on MCP registries; record which clients call. | ~1–2 wk | Key sign-ups/wk, MCP calls by identified clients, paid keys | ≥ 3 paid keys or ≥ 50 active free keys | < 10 sign-ups in 60 days |
| **C. Paid research + Pro alerts** | A $49 / $199 paid lane on the request page; Pro repositioned around following companies and getting alerts; sign-up prompt on private-company pages | ~1 wk | Request → paid %, cost per request (search + LLM + review), Pro sign-ups/wk, visitor → sign-up % | ≥ 5 paid requests, gross margin ≥ 50%, or ≥ 10 Pro | < 2 paid in 60 days |

Review on day 45 and again on day 90.
- **Put effort into the bets with the best dollars per visitor** and drop the rest.
- If none of the three earns anything, the problem is traffic, not monetisation. Go back to the growth plan and keep only ads running.

## 4. What not to do

- **Don't paywall the catalog, history or a basic MCP tier.** Free, sourced, linkable numbers are what bring in the Google visits, assistant citations and backlinks that every source above depends on.
- **Don't block or charge AI crawlers now.** At about 60 assistant fetches a day, citations are worth more than crawl fees.
- **Don't sell anything that was pulled through FRED,** or Freddie Mac or Docker Hub data, in an API, bulk export or licence. Don't sell World Bank series that aren't CC BY.
- **Don't try to sell an exclusive AI-training licence.** The data is already CC BY, and most of it is public domain.
- **Don't build enterprise sales or a PitchBook-style seat product** before the private-company set is deep and fresh.
- **Don't put ads in embeds, badges or API responses,** or use pop-up ad formats that hurt Core Web Vitals and click-through.
- **Don't launch a newsletter as a revenue line** before there are organic subscribers. And post nothing externally without asking the operator, per `growth-1000x.md`.
- **Don't change the CC BY licence of released data.** It can't be revoked and would cost trust. Sell terms and service instead.

---

## Appendix: sources (accessed 2026-11-29)

Most figures came from vendor pages; some are from search summaries of the URL shown. **(est.)** marks third-party estimates.

**Market and pricing**
- [1] FMP pricing, review of FMP's page dated 2026-11-06: https://edgrapi.com/blog/financial-modeling-prep-api-pricing
- [2] Massive (formerly Polygon) pricing: https://massive.com/pricing · rebrand: https://massive.com/blog/polygon-is-now-massive
- [3] Alpha Vantage premium: https://www.alphavantage.co/premium/
- [4] EODHD pricing: https://eodhd.com/pricing
- [5] Tiingo pricing: https://www.tiingo.com/about/pricing
- [6] Crunchbase pricing (est.): https://crustdata.com/reviews/crunchbase-pricing
- [7] Morningstar 2025 10-K (PitchBook segment): https://www.sec.gov/Archives/edgar/data/1289419/000128941926000017/a2025annualreport.htm · [7b] PitchBook per-user (est.): https://marketintelligencetools.com/reports/pitchbook-pricing/
- [8] CB Insights contracts (Vendr, est.): https://www.vendr.com/marketplace/cb-insights
- [9] Sacra plans: https://sacra.com/access/pro/
- [10] Stock Analysis Pro: https://stockanalysis.com/pro/ · traffic: https://stockanalysis.com/advertise/
- [11] Statista plans: https://www.statista.com/accounts/pa · revenue: https://en.wikipedia.org/wiki/Statista
- [12] Our World in Data funding: https://ourworldindata.org/funding
- [13] CompaniesMarketCap traffic (est.): https://www.semrush.com/website/companiesmarketcap.com/overview/ · ad revenue (est.): https://hypestat.com/info/companiesmarketcap.com
- [14] Macrotrends traffic (est.): https://www.semrush.com/website/macrotrends.net/overview/
- [15] Trading Economics plans (est.): https://www.tradersdna.com/trading-tools/trading-economics/
- [16] Data-marketplace price study (ICDE 2023): https://dspace.networks.imdea.org/bitstream/handle/20.500.12761/1672/ICDE23___Understanding_the_price_of_data_in_commercial_DMs%20(1).pdf?sequence=1
- [17] AWS Data Exchange / marketplaces compared: https://origindatapartners.com/guides/data-marketplaces-compared
- [18] Freemium conversion, First Page Sage: https://firstpagesage.com/seo-blog/saas-freemium-conversion-rates/
- [19] ChartMogul conversion report: https://chartmogul.com/reports/saas-conversion-report/
- [20] Cloudflare pay per crawl and crawl ratios: https://www.theregister.com/2025/07/01/cloudflare_creates_ai_crawler_toll/ · https://beancount.io/blog/2026/09/07/cloudflare-pay-per-crawl-ai-bot-revenue-bookkeeping-guide
- [21] Apify MCP monetisation: https://apify.com/mcp/developers
- [22] MCP monetisation share (est.): https://mcp-marketplace.io/blog/state-of-mcp-monetization-2026
- [23] Agent search pricing: https://www.tavily.com/pricing · https://exa.ai/pricing · https://brave.com/search/api/
- [24] Reddit licensing revenue: https://origindatapartners.com/guides/reddit-ai-data-licensing-deals
- [25] AI training-data price index: https://origindatapartners.com/guides/ai-training-data-price-index
- [26] Mediavine requirements: https://www.mediavine.com/mediavine-requirements/
- [27] Raptive eligibility: https://help.raptive.com/hc/en-us/articles/360032840891-Who-is-eligible-for-Raptive
- [28] RPM by niche (est.): https://earnifyhub.com/blog/blogging/blog-display-ad-rpm-by-niche-2026 · https://www.stackeddaily.org/raptive-vs-mediavine-vs-adsense-2026
- [29] EthicalAds rate card: https://www.ethicalads.io/advertisers/pricing/
- [30] Newsletter sponsorship CPMs (est.): https://voxbooster.com/blog/newsletter-sponsorship-statistics-2026/
- [31] Visualping plans: https://help.visualping.io/en/articles/14476033
- [32] Upwork market-research rates: https://www.upwork.com/hire/market-researchers/cost/
- [33] Seeking Alpha plans: https://www.matchmybroker.com/articles/seeking-alpha-subscriptions-compared · subscribers (est.): https://marketplace.referly.so/affiliate-programs/seeking-alpha
- [34] Koyfin plans (est.): https://costbench.com/software/financial-data-terminals/koyfin/
- [35] Microsoft Publisher Content Marketplace: https://searchengineland.com/microsoft-launches-publisher-content-marketplace-for-ai-licensing-468191
- [36] Datawrapper pricing (est.): https://www.saasworthy.com/product/datawrapper-de/pricing
- [37] Stripe agent payments (est. summary): https://belitsoft.com/financial-technology-trends-news/agentic-payments/stripe
- [38] Perplexity Comet Plus: https://www.engadget.com/ai/perplexity-has-cooked-up-a-new-way-to-pay-publishers-for-their-content-204255019.html

**Licensing and terms**
- [L1] SEC: https://www.sec.gov/privacy
- [L2] SEC fair access: https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data
- [L3] World Bank dataset licences: https://datacatalog.worldbank.org/public-licenses
- [L4] World Bank terms of use for datasets: https://www.worldbank.org/en/about/legal/terms-of-use-for-datasets
- [L5] FRED terms: https://fred.stlouisfed.org/legal/
- [L6] FRED API terms: https://fred.stlouisfed.org/docs/api/terms_of_use.html
- [L7] Freddie Mac linking and data terms: https://freddiemac.com/terms/linking.html · https://www.freddiemac.com/terms
- [L8] GitHub Terms of Service: https://docs.github.com/en/site-policy/github-terms/github-terms-of-service
- [L9] GitHub Acceptable Use Policies: https://docs.github.com/en/site-policy/acceptable-use-policies/github-acceptable-use-policies
- [L10] npm Open Source Terms: https://docs.npmjs.com/policies/open-source-terms
- [L11] PyPI BigQuery datasets: https://docs.pypi.org/api/bigquery/
- [L12] crates.io data access: https://crates.io/data-access
- [L13] Docker terms of service: https://www.docker.com/legal/docker-terms-service/
- [L14] Hugging Face terms of service: https://huggingface.co/terms-of-service
- [L15] *Feist Publications v. Rural Telephone*, 499 U.S. 340 (1991): https://supreme.justia.com/cases/federal/us/499/340/
