"""Open-access full-text retrieval. No model calls or database writes.

The caller must not claim full-text verification when retrieval fails.
"""
import json
import time
import logging
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

EUROPE_PMC="https://www.ebi.ac.uk/europepmc/webservices/rest"
USER_AGENT="DeepChannelResearch/3.0 (academic article verification)"

def _get_json(url, timeout=30, retries=1):
    for attempt in range(retries+1):
        started=time.monotonic()
        try:
            req=urllib.request.Request(url,headers={"User-Agent":USER_AGENT,"Accept":"application/json"})
            with urllib.request.urlopen(req,timeout=timeout) as response:
                data=json.load(response)
            logging.info("Europe PMC request success elapsed=%.2fs attempt=%d",time.monotonic()-started,attempt+1)
            return data
        except (OSError,ValueError) as exc:
            logging.warning("Europe PMC request failed elapsed=%.2fs attempt=%d type=%s",time.monotonic()-started,attempt+1,type(exc).__name__)
            if attempt==retries:
                raise
            time.sleep(2)


class FulltextProviderUnavailable(RuntimeError):
    """External full-text service unreachable; not a zero-results finding."""

def extract_sections(root):
    """Prefer methods/results/limitations over introduction; preserve section labels."""
    sections=[]
    for sec in root.findall(".//body//sec"):
        title_node=sec.find("title")
        title=" ".join(" ".join(title_node.itertext()).split()) if title_node is not None else "Body"
        paragraphs=[" ".join(" ".join(p.itertext()).split()) for p in sec.findall("./p")]
        body=" ".join(paragraphs).strip()
        if body:
            sections.append({"section":title[:120],"text":body[:2000]})
    if not sections:
        body=root.find(".//body")
        if body is not None:
            content=" ".join(" ".join(body.itertext()).split())[:12000]
            if content:
                return [{"section":"Body","text":content}]
        return []
    def priority(item):
        name=item["section"].lower()
        if any(word in name for word in ("result","finding","outcome")):return 0
        if any(word in name for word in ("method","material","participant","design")):return 1
        if any(word in name for word in ("limit","discussion","conclusion")):return 2
        return 3
    ranked=sorted(enumerate(sections),key=lambda pair:(priority(pair[1]),pair[0]))
    return [section for _,section in ranked[:8]]

def fetch_open_fulltext(ref):
    """Retrieve a real Europe PMC open full-text XML; never label an abstract as full text."""
    doi=ref["url"].removeprefix("https://doi.org/")
    query=urllib.parse.urlencode({"query":'DOI:"'+doi+'"',"format":"json","pageSize":5})
    try:
        records=[] if ref.get("pmcid") else _get_json(EUROPE_PMC+"/search?"+query,timeout=20,retries=1).get("resultList",{}).get("result",[])
        match=next((x for x in records if (x.get("doi") or "").lower()==doi.lower() and x.get("pmcid")),None)
        pmcid=ref.get("pmcid") or (match or {}).get("pmcid")
        if not pmcid:
            return None
        if not re.fullmatch(r"PMC[0-9]+",pmcid):
            return None
        req=urllib.request.Request(EUROPE_PMC+"/"+pmcid+"/fullTextXML",headers={"User-Agent":USER_AGENT})
        with urllib.request.urlopen(req,timeout=30) as response:
            raw=response.read(1800001)
            if len(raw)>1800000:
                return None  # Never parse or silently verify truncated XML
        root=ET.fromstring(raw)
        sections=extract_sections(root)
        if not sections:
            return None
        return {"pmcid":pmcid,"source":"Europe PMC fullTextXML",
                "sections":sections,"extraction_scope":"selected_sections_not_complete_paper"}
    except (OSError,ValueError,ET.ParseError,KeyError,StopIteration) as exc:
        logging.info("Full text unavailable for %s: %s",doi,type(exc).__name__)
        return None

def search_open_fulltext_candidates(query,limit=8):
    """Find DOI-bearing, openly accessible PMC articles before the editorial draft."""
    # The editor appends an editorial angle, not part of the topic.
    topic=re.sub(r"\s+(?:systematic review|longitudinal evidence|limitations replication|practical intervention|cross cultural evidence|recent advances)$","",query.strip(),flags=re.I)
    terms=re.findall(r"[A-Za-z][A-Za-z-]*",topic)[:6]
    if not terms:
        return []
    scoped=" AND ".join(f'(TITLE:"{word}" OR ABSTRACT:"{word}")' for word in terms)
    params=urllib.parse.urlencode({"query":scoped+" AND OPEN_ACCESS:Y AND IN_PMC:Y AND HAS_ABSTRACT:Y",
                                   "format":"json","resultType":"core","pageSize":min(limit,20)})
    try:
        records=_get_json(EUROPE_PMC+"/search?"+params,timeout=30,retries=1).get("resultList",{}).get("result",[])
        candidates=[]
        for item in records:
            doi=(item.get("doi") or "").strip()
            abstract=re.sub(r"<[^>]+>"," ",item.get("abstractText") or "").strip()
            if doi and len(abstract)>=100 and item.get("pmcid"):
                candidates.append({"title":item.get("title") or "", "url":"https://doi.org/"+doi,
                                   "abstract":abstract[:3500],"pmcid":item["pmcid"]})
        return candidates
    except (OSError,ValueError,KeyError) as exc:
        logging.warning("Europe PMC open access discovery unavailable: %s: %s",type(exc).__name__,str(exc)[:180])
        raise FulltextProviderUnavailable("Europe PMC discovery unavailable: "+type(exc).__name__) from exc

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


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    for label, term in [("doi", 'DOI:"10.1037/0003-066X.55.1.68"'),
                        ("broad", "emotion regulation limitations replication AND OPEN_ACCESS:Y AND IN_PMC:Y AND HAS_ABSTRACT:Y")]:
        params=urllib.parse.urlencode({"query":term,"format":"json","resultType":"lite" if label=="doi" else "core","pageSize":1 if label=="doi" else 8})
        logging.info("Probe %s",label)
        try:
            _get_json(EUROPE_PMC+"/search?"+params,timeout=20,retries=0)
        except (OSError,ValueError):
            continue
    logging.info("Probe scoped discovery")
    candidates=search_open_fulltext_candidates("emotion regulation limitations replication")
    logging.info("Eligible candidates: %d",len(candidates))
    for candidate in candidates[:3]:
        article=fetch_open_fulltext(candidate)
        if article:
            logging.info("Retrieved %s sections=%d",article["pmcid"],len(article["sections"]))
            break
    else:
        raise SystemExit("No verified XML in first three candidates")
