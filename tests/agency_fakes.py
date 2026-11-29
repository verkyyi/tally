"""A fake network for the US agencies' readers (free_sources AGENCIES): each agency answers from small fixtures, in the
formats their real endpoints were seen to use on 2026-11-29. Not a test module: test_agencies and test_states use it."""
import io
import json
import zipfile
from urllib.parse import parse_qs, urlsplit


class Resp:
    def __init__(self, status, body=b"", headers=None):
        self.status_code, self.headers = status, headers or {}
        self.content = body if isinstance(body, bytes) else body.encode()
        self.text = self.content.decode("utf-8", "replace")


def xlsx(rows):
    """A minimal Excel file whose first sheet holds rows (lists of text, None for an empty cell), in shared strings."""
    shared, sheet = [], []
    for r, row in enumerate(rows, 1):
        cells = []
        for c, v in enumerate(row):
            if v is None:
                continue
            col = ""
            n = c + 1
            while n:
                n, rem = divmod(n - 1, 26)
                col = chr(65 + rem) + col
            shared.append(str(v))
            cells.append(f'<c r="{col}{r}" t="s"><v>{len(shared) - 1}</v></c>')
        sheet.append(f'<row r="{r}">{"".join(cells)}</row>')
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/sharedStrings.xml", f'<sst {ns}>' + "".join(f"<si><t>{s}</t></si>" for s in shared) + "</sst>")
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet {ns}><sheetData>{"".join(sheet)}</sheetData></worksheet>')
    return buf.getvalue()


def bls_answer(series, ids, y0, y1):
    """BLS v2 JSON for series {id: [(YYYY-MM, value)]} between two years, newest first as BLS lists them, with an annual average (M13)."""
    out = []
    for sid in ids:
        data = [{"year": ym[:4], "period": "M" + ym[5:7], "value": str(v)} for ym, v in sorted(series.get(sid, []), reverse=True) if y0 <= int(ym[:4]) <= y1]
        if data:
            data.insert(0, {"year": data[0]["year"], "period": "M13", "value": "9.9"})
        out.append({"seriesID": sid, "data": data})
    return {"status": "REQUEST_SUCCEEDED", "message": [], "Results": {"series": out}}


class Net:
    """httpx.get and httpx.post for the agencies. Fixtures are plain dicts; every request is kept in .asked."""

    def __init__(self, bls=None, bea_nipa=None, bea_regional=None, pop=None, h08=None, fhfa=None, frb=None, yields=None, debt=None,
                 eia=None, claims=None, pmms=None, fred=None, bls_limit_after=None):
        self.bls, self.bea_nipa, self.bea_regional = bls or {}, bea_nipa or {}, bea_regional or {}
        self.pop, self.h08, self.fhfa, self.frb = pop or {}, h08 or {}, fhfa or {}, frb or {}
        self.yields, self.debt, self.eia, self.claims, self.pmms, self.fred = yields or {}, debt or [], eia or {}, claims or [], pmms or [], fred or {}
        self.bls_limit_after, self.asked = bls_limit_after, []

    def get(self, url, **kw):
        self.asked.append(("GET", url))
        u, q = urlsplit(url), parse_qs(urlsplit(url).query)
        host = u.hostname or ""
        if host == "apps.bea.gov":
            if q.get("datasetname") == ["NIPA"]:
                rows = [{"SeriesCode": code, "TimePeriod": p, "DataValue": f"{v:,}"} for code, pts in self.bea_nipa.get(q["TableName"][0], {}).items() for p, v in pts]
            else:
                table = self.bea_regional.get((q["TableName"][0], q["LineCode"][0]))
                if table is None:
                    return Resp(200, json.dumps({"BEAAPI": {"Results": {"Error": {"APIErrorCode": "40", "APIErrorDescription": "invalid TableName"}}}}))
                rows = [{"GeoFips": fips + "000", "TimePeriod": y, "DataValue": f"{v:,}"} for fips, pts in table.items() for y, v in pts] + [{"GeoFips": "00000", "TimePeriod": "2024", "DataValue": "1"}]
            return Resp(200, json.dumps({"BEAAPI": {"Results": {"Data": rows}}}))
        if host == "www2.census.gov" and url.endswith("h08.xlsx"):
            years = sorted({y for v in self.h08.values() for y in v}, reverse=True)
            head = ["State"] + [x for y in years for x in (f"{y} (40)" if y == 2017 else str(y), None)]
            body = [["Table H-8. Median Household Income by State"], ["Current Dollars"], head, [None] + ["Median income", "Standard error"] * len(years)]
            body += [[name] + [x for y in years for x in (str(v.get(y, 0) // 2), "1")] for name, v in self.h08.items()]
            body += [[], ["2025 Dollars"], head, [None] + ["Median income", "Standard error"] * len(years)]
            body += [[name] + [x for y in years for x in (str(v.get(y, "")), "1")] for name, v in self.h08.items()]
            return Resp(200, xlsx(body))
        if host == "www2.census.gov":
            for key, text in self.pop.items():
                if key in url:
                    return Resp(200, text)
            return Resp(404, "<html>not found</html>")
        if host == "www.fhfa.gov":
            return Resp(200, "".join(f"{st},{y},{qq},{v}\n" for st, pts in self.fhfa.items() for y, qq, v in pts))
        if host == "www.federalreserve.gov":
            rel = q["rel"][0]
            cols = self.frb.get(rel, {})
            ids = list(cols)
            dates = sorted({d for pts in cols.values() for d in pts})
            lines = ['"Series Description",' + ",".join(f'"{i} description"' for i in ids), '"Unit:",' + ",".join('"x"' for _ in ids),
                     '"Multiplier:",' + ",".join('"1"' for _ in ids), '"Currency:",' + ",".join('"NA"' for _ in ids),
                     '"Unique Identifier: ",' + ",".join(f'"{rel}/{rel}/{i}"' for i in ids), '"Time Period",' + ",".join(f'"{i}"' for i in ids)]
            lines += [d + "," + ",".join(str(cols[i].get(d, "ND")) for i in ids) for d in dates]
            return Resp(200, "\n".join(lines) + "\n")
        if host == "home.treasury.gov":
            year = int(u.path.split("/")[-2])
            days = self.yields.get(year)
            if days is None:
                return Resp(200, 'Date,"1 Mo"\n')
            return Resp(200, 'Date,"1 Mo","2 Yr","10 Yr"\n' + "".join(f"{d},4.00,{two},{ten}\n" for d, two, ten in days))
        if host == "api.fiscaldata.treasury.gov":
            return Resp(200, json.dumps({"data": [{"record_date": d, "tot_pub_debt_out_amt": f"{v:.2f}"} for d, v in self.debt]}))
        if host == "api.eia.gov":
            series = q["facets[series][]"][0]
            return Resp(200, json.dumps({"response": {"data": [{"period": p, "series": series, "value": v} for p, v in self.eia.get(series, [])]}}))
        if host == "www.freddiemac.com":
            return Resp(200, "date,pmms30,pmms30p,pmms15\n" + "".join(f"{d},{v}, ,\n" for d, v in self.pmms))
        if host == "fred.stlouisfed.org":
            sid = q["id"][0]
            if sid not in self.fred:
                return Resp(404, "<html>not found</html>")
            return Resp(200, f"observation_date,{sid}\n" + "".join(f"{d},{v}\n" for d, v in self.fred[sid]))
        return Resp(404, "<html>not found</html>")

    def post(self, url, data=None, json=None, **kw):
        self.asked.append(("POST", url, json if json is not None else data))
        host = urlsplit(url).hostname
        if host == "api.bls.gov":
            n = sum(1 for a in self.asked if a[0] == "POST" and "bls" in a[1])
            if self.bls_limit_after is not None and n > self.bls_limit_after:
                return Resp(200, _json({"status": "REQUEST_NOT_PROCESSED", "message": ["daily threshold for total number of requests allocated to the user has been reached"], "Results": {}}))
            return Resp(200, _json(bls_answer(self.bls, json["seriesid"], int(json["startyear"]), int(json["endyear"]))))
        if host == "oui.doleta.gov":
            weeks = "".join(f"<week><weekEnded>{d}</weekEnded><InitialClaims><NSA>1</NSA><SF>1</SF><SA>{v:,}</SA><SA4WK>&#160;</SA4WK></InitialClaims></week>" for d, v in self.claims)
            return Resp(200, f'<r539cyNational rundate="11/29/2026">{weeks}</r539cyNational>')
        return Resp(404, "")


def _json(d):
    return json.dumps(d)


POP_HEAD = "SUMLEV,REGION,DIVISION,STATE,NAME,"


def pop_files(people):
    """The three Census population files for {fips: {year: people}}, keyed by a piece of each address; Vintage 2026 is not out."""
    int00 = "REGION,DIVISION,STATE,NAME,SEX,ORIGIN,RACE,AGEGRP," + ",".join(f"POPESTIMATE{y}" for y in range(2000, 2010)) + "\n"
    int00 += "".join(f"0,0,{int(f)},x,0,0,0,0," + ",".join(str(v.get(y, "")) for y in range(2000, 2010)) + "\n"
                     f"0,0,{int(f)},x,1,0,0,0," + ",".join("1" for _ in range(2000, 2010)) + "\n" for f, v in people.items())
    v20 = POP_HEAD + ",".join(f"POPESTIMATE{y}" for y in range(2010, 2021)) + "\n"
    v20 += "".join(f"{'010' if f == '00' else '040'},0,0,{f},x," + ",".join(str(v.get(y, "")) for y in range(2010, 2021)) + "\n" for f, v in people.items())
    v25 = POP_HEAD + ",".join(f"POPESTIMATE{y}" for y in range(2020, 2026)) + "\n"
    v25 += "".join(f"{'010' if f == '00' else '040'},0,0,{f},x," + ",".join(str(v.get(y, "")) for y in range(2020, 2026)) + "\n" for f, v in people.items())
    v25 += "050,0,0,06,a county,1,1,1,1,1,1\n"
    return {"st-est00int-alldata.csv": int00, "nst-est2020-alldata.csv": v20, "2020-2025/state/totals/NST-EST2025-ALLDATA.csv": v25}
