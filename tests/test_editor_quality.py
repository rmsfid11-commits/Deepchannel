"""Run with: python -m unittest discover -s tests -p 'test_editor_quality.py'."""
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch
import editor_engine as engine
import editor_fulltext

class QualityGateTests(unittest.TestCase):
    def setUp(self):
        self.refs=[{"title":"Study","url":"https://doi.org/10.1234/example",
                    "abstract":"A sample of participants completed a questionnaire about their experience and reported outcomes. The study reports associations, not intervention effects.",
                    "evidence_scope":"full_text","full_text":{"pmcid":"PMC12345","sections":[{"section":"Results","text":"The study reports associations, not intervention effects."}]}}}]
    def review(self,issues):
        return {"scores":{k:3 for k in engine.METRICS},
                "supported":True,"on_topic":True,
                "claims":[{"claim":"Reported association","type":"EVIDENCE",
                           "source":self.refs[0]["url"],
                           "quote":"The study reports associations, not intervention effects."}],
                "issues":issues,"lessons":["a","b","c"]}
    def test_severity_normalization(self):
        items=engine.normalized_review_issues(["critical: wrong claim","caution: unclear measure","editorial: style"])
        self.assertEqual([i["severity"] for i in items],["critical","caution","editorial"])
    def test_unprefixed_legacy_fails_closed(self):
        self.assertEqual(engine.normalized_review_issues(["unknown issue"])[0]["severity"],"critical")
    def test_editorial_only_does_not_block(self):
        self.assertTrue(engine.validate_claude_review(self.review([{"severity":"editorial","detail":"Style"}]),self.refs))
    def test_caution_blocks(self):
        self.assertFalse(engine.validate_claude_review(self.review([{"severity":"caution","detail":"Unclear scale"}]),self.refs))
    def test_invalid_quote_blocks(self):
        review=self.review([])
        review["claims"][0]["quote"]="This fabricated sentence is not present in the abstract."
        self.assertFalse(engine.validate_claude_review(review,self.refs))
    def test_evidence_brief_scope(self):
        brief=engine.research_evidence_brief(self.refs)[0]
        self.assertEqual(brief["evidence_scope"],"abstract_only")
        self.assertEqual(brief["doi_url"],self.refs[0]["url"])
    def test_abstract_only_cannot_verify_central_claim(self):
        self.refs[0]["evidence_scope"]="abstract_only"
        self.assertFalse(engine.validate_claude_review(self.review([]),self.refs))
    def test_fulltext_enrichment_no_network(self):
        with patch.object(editor_fulltext,"fetch_open_fulltext",return_value=None) as lookup:
            enriched=editor_fulltext.enrich_fulltexts(self.refs)
        lookup.assert_called_once()
        self.assertEqual(enriched[0]["evidence_scope"],"abstract_only")
        self.assertEqual(self.refs[0]["evidence_scope"],"full_text")

    def test_fulltext_enrichment_verified(self):
        full={"pmcid":"PMC12345","source":"Europe PMC fullTextXML",
              "sections":[{"section":"Results","text":"Observed association."}]}
        with patch.object(editor_fulltext,"fetch_open_fulltext",return_value=full):
            enriched=editor_fulltext.enrich_fulltexts(self.refs)
        self.assertEqual(enriched[0]["evidence_scope"],"full_text")
        self.assertEqual(enriched[0]["full_text"]["pmcid"],"PMC12345")

    def test_fulltext_section_priority(self):
        root=ET.fromstring('<article><body><sec><title>Introduction</title><p>Background.</p></sec><sec><title>Methods</title><p>Sample design.</p></sec><sec><title>Results</title><p>Observed association.</p></sec></body></article>')
        sections=editor_fulltext.extract_sections(root)
        self.assertEqual([x["section"] for x in sections],["Results","Methods","Introduction"])

    def test_counts(self):
        self.assertEqual(engine.review_issue_counts(self.review(["critical: A","caution: B","editorial: C"])),
                         {"critical":1,"caution":1,"editorial":1})

if __name__=="__main__":
    unittest.main()
