"""Local research anchor; only a bounded query, never chat history, leaves retrieval."""
import json,re

STOP={'about','after','again','because','before','could','different','does','equation','from','have','into','just','question','really','said','should','something','that','their','there','these','they','this','those','what','when','where','which','while','with','would','your','youre'}


def terms(text):
    return {w for w in re.findall(r'[a-z]{5,}',text.lower()) if w not in STOP}


def followup_query(body, anchor, previous_answer):
    # Concrete new subjects with no overlap are not forced into an old topic.
    linking=bool(re.match(r'^(?:so\b|and\b|but\b|what about\b|how (?:does|do|is|are) (?:that|it)\b|where\b)',body,re.I)
                 or re.search(r'\b(?:that|this|it|its|they|their|those|there)\b',body,re.I))
    overlap=terms(body) & terms(anchor+' '+previous_answer.split('Sources:')[0])
    strong_link=bool(re.match(r'^(?:so|and|but)\b',body,re.I))
    if not (linking and (overlap or strong_link)):
        return None
    subject=re.sub(r'^(?:what|which|who|where|when|how)\b.*?\b(?:is|are|does|do|was|were)\s+', '',anchor,flags=re.I).rstrip('?.! ')
    query=subject+' — '+body
    return query if len(query)<=300 else anchor[:130].rstrip()+' — '+body[:165].rstrip()


def challenge_query(body, topics):
    if not re.search(r"\b(?:are you sure|is that (?:right|correct|true)|why did you say|you (?:just )?said|that(?:'s| is) (?:wrong|incorrect|not right))\b|\b(?:correct|reconsider|verify|check)\b.{0,50}\b(?:earlier|previous|last)\b.{0,30}\b(?:answer|explanation|claim)\b",body,re.I):
        return None
    for topic in reversed(topics):
        if topic.upper() in {'RESET','/RESET'}:break
        if topic.strip():
            return (topic[:130].rstrip()+' — '+body[:165].rstrip())
    return None


def evidence_covers_followup(question,hits):
    # A lexical off-topic check, not an entailment/fact checker.
    requested={word[:6] for word in terms(question)}-{'phenom','scienc'}
    if not requested:return True
    available={word[:6] for hit in hits for word in terms(hit.get('title','')+' '+hit.get('snippet',''))}
    return len(requested & available)>=min(2,len(requested))


class ResearchContext:
    def __init__(self,db):
        self.db=db
        db.execute('CREATE TABLE IF NOT EXISTS research_context (sender TEXT PRIMARY KEY,anchor TEXT,answer TEXT,hits TEXT,created REAL)')
    def get(self,sender,now):
        row=self.db.execute('SELECT anchor,answer,hits FROM research_context WHERE sender=? AND created>?',(sender,now-1800)).fetchone()
        return row if row else None
    def save(self,sender,query,answer,hits,now,keep_anchor=False):
        old=self.get(sender,now)
        anchor=old[0] if keep_anchor and old else query
        self.db.execute('INSERT INTO research_context VALUES (?,?,?,?,?) ON CONFLICT(sender) DO UPDATE SET anchor=excluded.anchor,answer=excluded.answer,hits=excluded.hits,created=excluded.created',(sender,anchor,answer,json.dumps(hits),now))
    def clear(self,sender):
        self.db.execute('DELETE FROM research_context WHERE sender=?',(sender,))
