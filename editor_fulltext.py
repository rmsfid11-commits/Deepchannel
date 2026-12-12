"""Open-access full-text retrieval. No model calls or database writes.

The caller must not claim full-text verification when retrieval fails.
"""
import json
import logging
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

EUROPE_PMC="https://www.ebi.ac.uk/europepmc/webservices/rest"

def fetch_open_fulltext(ref):
    """Retrieve a real Europe PMC open full-text XML; never label an abstract as full text."""
    doi=ref["url"].removeprefix("https://doi.org/")
    query=urllib.parse.urlencode({"query":"DOI:"+doi,"format":"json","pageSize":5})
    try:
        with urllib.request.urlopen(EUROPE_PMC+"/search?"+query,timeout=12) as response:
            records=json.load(response).get("resultList",{}).get("result",[])
        match=next((x for x in records if (x.get("doi") or "").lower()==doi.lower() and x.get("pmcid")),None)
        if not match:
            return None
        pmcid=match["pmcid"]
        if not re.fullmatch(r"PMC[0-9]+",pmcid):
            return None
        with urllib.request.urlopen(EUROPE_PMC+"/"+pmcid+"/fullTextXML",timeout=18) as response:
            raw=response.read(1800000)
        root=ET.fromstring(raw)
        sections=[]
        for sec in root.findall(".//body//sec"):
            title=" ".join(" ".join(sec.find("title").itertext()).split()) if sec.find("title") is not None else "Body"
            # Direct paragraphs only; nested sections are processed separately.
            paragraphs=[" ".join(" ".join(p.itertext()).split()) for p in sec.findall("./p")]
            body=" ".join(paragraphs).strip()
            if body:
                sections.append({"section":title[:120],"text":body[:2000]})
        if not sections:
            body=root.find(".//body")
            if body is not None:
                sections=[{"section":"Body","text":" ".join(" ".join(body.itertext()).split())[:12000]}]
        if not sections:
            return None
        return {"pmcid":pmcid,"source":"Europe PMC fullTextXML","sections":sections[:8]}
    except (OSError,ValueError,ET.ParseError,KeyError,StopIteration) as exc:
        logging.info("Full text unavailable for %s: %s",doi,type(exc).__name__)
        return None

def enrich_fulltexts(refs):
    enriched=[]
    for ref in refs:
        item=dict(ref)
        full=fetch_open_fulltext(ref)
        if full:
            item["full_text"]=full
            item["evidence_scope"]="full_text"
        else:
            item["evidence_scope"]="abstract_only"
        enriched.append(item)
    return enriched

