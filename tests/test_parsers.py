import agent.data as D
import alerts

F4 = """<SEC-DOCUMENT><XML><?xml version="1.0"?>
<ownershipDocument><issuer><issuerCik>0000789019</issuerCik><issuerTradingSymbol>msft</issuerTradingSymbol></issuer>
<reportingOwner><reportingOwnerId><rptOwnerName>DOE JANE</rptOwnerName></reportingOwnerId>
<reportingOwnerRelationship><isDirector>0</isDirector><isOfficer>1</isOfficer><officerTitle>EVP, CFO</officerTitle></reportingOwnerRelationship></reportingOwner>
<nonDerivativeTable><nonDerivativeTransaction><transactionCoding><transactionCode>S</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>5000</value></transactionShares><transactionPricePerShare><value>410.5</value></transactionPricePerShare></transactionAmounts></nonDerivativeTransaction>
<nonDerivativeTransaction><transactionCoding><transactionCode>M</transactionCode></transactionCoding></nonDerivativeTransaction></nonDerivativeTable>
<footnotes><footnote id="F1">Sold pursuant to a Rule 10b5-1 trading plan.</footnote></footnotes></ownershipDocument></XML></SEC-DOCUMENT>"""
p = D.parse_form4(F4)
assert p["ticker"] == "MSFT" and p["title"] == "EVP, CFO" and len(p["tx"]) == 1, p
assert p["tx"][0]["value"] == 5000 * 410.5 and p["tx"][0]["planned"]

assert D.item_codes(["2.02", "9.01"]) == ["2.02", "9.01"]
assert D.item_codes(["Results of Operations and Financial Condition"]) == ["2.02"]

RSS = """<?xml version="1.0"?><rss><channel><item><title>Apple &amp; co rise</title><link>https://a</link>
<pubDate>Fri, 18 Dec 2026 14:00:00 GMT</pubDate></item></channel></rss>"""
r = D._rss(RSS); assert r[0]["title"] == "Apple & co rise" and r[0]["ts"] > 0

class R:  # fake atom response
    ok = True
    text = """<feed><entry><title>4 - MICROSOFT CORP (0000789019) (Issuer)</title>
<link rel="alternate" type="text/html" href="https://www.sec.gov/Archives/edgar/data/789019/000106299326000123/0001062993-26-000123-index.htm"/>
<id>urn:tag:sec.gov,2008:accession-number=0001062993-26-000123</id></entry></feed>"""
alerts.http_get = lambda *a, **k: R()
e = alerts.current_filings("4")
assert e[0]["cik"] == 789019 and e[0]["accession"] == "0001062993-26-000123" and e[0]["role"] == "Issuer", e

from agent.telegram import _chunks
ch = _chunks(("x" * 100 + "\n") * 100)
assert all(len(c) <= 3901 for c in ch) and sum(len(c) for c in ch) in (10100, 10101)
print("parsers OK")
