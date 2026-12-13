"""Open-access full-text retrieval. No model calls or database writes.

The caller must not claim full-text verification when retrieval fails.
"""
import json
import time
import logging
import re
import urllib.error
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
            if isinstance(exc,urllib.error.HTTPError) and exc.code in (429,503):
                raise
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

def article_identity(article):
    """Only the primary article's own identifiers may authenticate its body."""
    meta=article.find("./front/article-meta")
    if article.tag!="article" or meta is None or article.find("./body") is None:
        return None
    dois=set()
    pmcs=set()
    for node in meta.findall("article-id"):
        kind=node.get("pub-id-type","").lower()
        value=(node.text or "").strip()
        if kind=="doi":
            dois.add(re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)","",value.lower()))
        if kind in ("pmc","pmcid"):
            pmcs.add("PMC"+value.upper().removeprefix("PMC"))
    if len(dois)!=1 or len(pmcs)!=1:
        return None
    doi=dois.pop()
    pmc=pmcs.pop()
    if re.fullmatch(r"10\.[0-9]+/\S+",doi) and re.fullmatch(r"PMC[0-9]+",pmc):
        return pmc,doi
    return None

def _europe_fulltext(ref):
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
        if article_identity(root)!=(pmcid,doi.strip().lower()):
            return None
        sections=extract_sections(root)
        if not sections:
            return None
        return {"pmcid":pmcid,"source":"Europe PMC fullTextXML",
                "sections":sections,"extraction_scope":"selected_sections_not_complete_paper"}
    except (OSError,ValueError,ET.ParseError,KeyError,StopIteration) as exc:
        logging.info("Full text unavailable for %s: %s",doi,type(exc).__name__)
        return None

NCBI="https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"

class _FetchedPMC(dict):
    """In-memory candidate parsed directly from EFetch."""

def _ncbi_xml(ids):
    params=urllib.parse.urlencode(dict(db="pmc",id=",".join(ids),retmode="xml",tool="DeepChannelResearch"))
    request=urllib.request.Request(NCBI+"efetch.fcgi?"+params,headers={"User-Agent":USER_AGENT})
    with urllib.request.urlopen(request,timeout=18) as response:
        raw=response.read(6000001)
    if len(raw)>6000000:
        raise ValueError("PMC XML too large")
    root=ET.fromstring(raw)
    if root.tag!="pmc-articleset" or root.find(".//ERROR") is not None:
        raise ValueError("Unexpected PMC response")
    found=[]
    for article in root.findall("./article"):
        meta=article.find("./front/article-meta")
        if meta is None or article.find("./body") is None:
            continue
        identity=article_identity(article)
        if not identity or identity[0] not in {"PMC"+i for i in ids}:
            continue
        pmcid,doi=identity
        sections=extract_sections(article)
        if not sections:
            continue
        def field(path):
            node=meta.find(path)
            return " ".join("".join(node.itertext()).split()) if node is not None else ""
        found.append(_FetchedPMC(title=field("title-group/article-title"),abstract=field("abstract")[:3500],
                          url="https://doi.org/"+doi,pmcid=pmcid,
                          full_text=dict(pmcid=pmcid,source="NCBI PMC EFetch",sections=sections,
                                         extraction_scope="selected_sections_not_complete_paper")))
    return found

def _ncbi_search(terms,limit,offset=0,*,trace=None,seen=()):
    query=" AND ".join(f'"{w}"[Title/Abstract]' for w in terms)+" AND open access[filter]"
    params=urllib.parse.urlencode(dict(db="pmc",term=query,retmode="json",retstart=offset,retmax=min(limit,8),tool="DeepChannelResearch"))
    try:
        req=urllib.request.Request(NCBI+"esearch.fcgi?"+params,headers={"User-Agent":USER_AGENT})
        with urllib.request.urlopen(req,timeout=15) as response:
            result=json.load(response)["esearchresult"]
        if result.get("errorlist") or result.get("ERROR"):
            raise ValueError("PMC search error")
        ids=[i for i in result["idlist"] if re.fullmatch("[0-9]+",i)]
        candidates=[]
        errors=consecutive=0
        consumed=0
        for start in range(0,len(ids),3):
            time.sleep(0.4)
            try:
                batch=_ncbi_xml(ids[start:start+3])
                consumed=min(start+3,len(ids))
            except (OSError,ValueError,ET.ParseError):
                errors+=1
                consecutive+=1
                if consecutive>=2:break
                continue
            consecutive=0
            candidates.extend(x for x in batch if x["title"] and len(x["abstract"])>=100)
            if sum(x["url"].lower() not in seen for x in candidates)>=3:
                break
        if not candidates and errors:
            raise ValueError("PMC article retrieval incomplete")
        if trace is not None:trace["ncbi_next"]=offset+consumed
        logging.info("NCBI PMC verified candidates=%d",len(candidates))
        return candidates[:limit]
    except (OSError,ValueError,KeyError,ET.ParseError) as exc:
        raise FulltextProviderUnavailable("NCBI PMC discovery unavailable: "+type(exc).__name__) from exc

def fetch_open_fulltext(ref):
    full=_europe_fulltext(ref)
    if full:
        return full
    pmcid=ref.get("pmcid") or ""
    if re.fullmatch("PMC[0-9]+",pmcid):
        try:
            time.sleep(0.4)
            for item in _ncbi_xml([pmcid[3:]]):
                if item["pmcid"]==pmcid and item["url"].lower()==ref["url"].lower():
                    return item["full_text"]
        except (OSError,ValueError,ET.ParseError) as exc:
            logging.warning("NCBI PMC XML failed %s %s",pmcid,type(exc).__name__)
    return None

def search_open_fulltext_candidates(query,limit=8,*,page=1,trace=None,seen=(),ncbi_offset=0):
    """Find DOI-bearing, openly accessible PMC articles before the editorial draft."""
    # The editor appends an editorial angle, not part of the topic.
    topic=re.sub(r"\s+(?:systematic review|longitudinal evidence|limitations replication|practical intervention|cross cultural evidence|recent advances)$","",query.strip(),flags=re.I)
    if page not in (1,2,3):raise ValueError("Invalid discovery page")
    terms=re.findall(r"[A-Za-z][A-Za-z-]*",topic)[:6]
    if not terms:
        return []
    def ncbi():
        offset=ncbi_offset
        if trace is not None:trace.update(provider="NCBI",offset=offset)
        return _ncbi_search(terms,limit,offset,trace=trace,seen=seen)
    if page==3:return ncbi()
    if trace is not None:trace["provider"]="Europe PMC"
    scoped=" AND ".join(f'(TITLE:"{word}" OR ABSTRACT:"{word}")' for word in terms)
    params=urllib.parse.urlencode({"query":scoped+" AND OPEN_ACCESS:Y AND IN_PMC:Y AND HAS_ABSTRACT:Y",
                                   "format":"json","resultType":"core","pageSize":min(limit,20),"cursorMark":"*"})
    used={u.strip().lower() for u in seen}
    fields=dict(urllib.parse.parse_qsl(params))
    visited=set()
    try:
        # One extra page on a duplicate-only first attempt. No repeated cursor.
        for number in range(1,3):
            cursor=fields["cursorMark"]
            if not cursor or cursor in visited:break
            visited.add(cursor)
            response=_get_json(EUROPE_PMC+"/search?"+urllib.parse.urlencode(fields),timeout=30,retries=1)
            fields["cursorMark"]=response.get("nextCursorMark")
            if number<page:continue
            records=response.get("resultList",{}).get("result",[])
            candidates=[]
            for item in records:
                doi=(item.get("doi") or "").strip()
                abstract=re.sub(r"<[^>]+>"," ",item.get("abstractText") or "").strip()
                if doi and len(abstract)>=100 and item.get("pmcid"):
                    candidates.append({"title":item.get("title") or "", "url":"https://doi.org/"+doi,
                                       "abstract":abstract[:3500],"pmcid":item["pmcid"]})
            fresh=sum(x["url"].lower() not in used for x in candidates)
            if trace is not None:
                trace.setdefault("pages",[]).append(dict(page=number,total=len(candidates),fresh=fresh))
            if fresh:return candidates
    except (OSError,ValueError,KeyError) as exc:
        logging.warning("Europe PMC open access discovery unavailable: %s: %s",type(exc).__name__,str(exc)[:180])
    return ncbi()

def enrich_fulltexts(refs):
    enriched=[]
    for ref in refs:
        item=dict(ref)
        full=ref.get("full_text") if isinstance(ref,_FetchedPMC) else fetch_open_fulltext(ref)
        item.pop("full_text",None)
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
        article=candidate.get("full_text") or fetch_open_fulltext(candidate)
        if article:
            logging.info("Retrieved %s sections=%d",article["pmcid"],len(article["sections"]))
            break
    else:
        raise SystemExit("No verified XML in first three candidates")
