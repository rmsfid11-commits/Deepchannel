"""Persistent lesson registry; exact deduplication, provenance and scoped retrieval."""
import hashlib
import re
from psycopg.types.json import Jsonb

def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS editorial_memory (
      id text PRIMARY KEY, lesson text NOT NULL, scope text NOT NULL,
      evidence jsonb NOT NULL, state text NOT NULL DEFAULT 'candidate',
      created timestamptz DEFAULT now())""")

def normalize(s):
    return re.sub(r'\s+',' ',s.strip()).casefold()

def remember(db, category, cycle_id, lessons):
    init(db)
    for lesson in lessons:
        if not isinstance(lesson,str) or not lesson.strip():continue
        key=hashlib.sha256((category+'\n'+normalize(lesson)).encode()).hexdigest()
        db.execute("""INSERT INTO editorial_memory(id,lesson,scope,evidence)
        VALUES (%s,%s,%s,%s) ON CONFLICT(id) DO UPDATE SET evidence=
        CASE WHEN editorial_memory.evidence @> EXCLUDED.evidence THEN editorial_memory.evidence
        ELSE editorial_memory.evidence || EXCLUDED.evidence END""",
        (key,lesson.strip(),category,Jsonb([cycle_id])))

def backfill(db):
    init(db)
    for cid,category,lessons in db.execute("""SELECT id,category,result->'lessons'
      FROM editorial_cycles WHERE status='completed' AND result->>'passed'='true'""").fetchall():
        if isinstance(lessons,list):remember(db,category,cid,lessons)

def retrieve(db,category,limit=5):
    init(db)
    return db.execute("""SELECT id,lesson,scope,state FROM editorial_memory
      WHERE scope IN (%s,'common') AND state IN ('candidate','verified')
      ORDER BY (state='verified') DESC,jsonb_array_length(evidence) DESC,created DESC,id LIMIT %s""",
      (category,limit)).fetchall()
