"""Owner-only reaction journal. Static prompts; feedback never reaches inference."""
import re
import unicodedata


def normalize(text):
    text = unicodedata.normalize('NFKC', text).translate(str.maketrans({'“':'"','”':'"','’':"'",'…':'...','–':'-','—':'-'}))
    return ' '.join(text.split())


def reaction_feedback(form):
    body = form.get('Body', '').strip()
    match = re.fullmatch(r'(Liked|Disliked)\s+[“"](.*)[”"]', body, re.I | re.S)
    if match:
        return ('positive' if match[1].lower() == 'liked' else 'negative', match[2])
    # Explicit thumbs reactions count; hearts/laughs/removals remain ignored.
    match = re.fullmatch(r'Reacted\s+(👍|👎)[🏻🏼🏽🏾🏿]?\s+to\s+[“"](.*)[”"]', body, re.I | re.S)
    if match:
        return ('positive' if match[1] == '👍' else 'negative', match[2])
    return None


class FeedbackJournal:
    def __init__(self, db):
        self.db = db
        db.execute('''CREATE TABLE IF NOT EXISTS feedback_entries (
            id INTEGER PRIMARY KEY, reaction_sid TEXT UNIQUE, sender TEXT,
            rating TEXT, created REAL, target_sid TEXT, target_outbound_sid TEXT,
            target_kind TEXT, match_status TEXT, question TEXT, answer TEXT,
            comment TEXT, comment_sid TEXT, completed REAL, status TEXT)''')

    def pending(self, sender):
        return self.db.execute("SELECT id,rating,target_kind,match_status FROM feedback_entries WHERE sender=? AND status='pending' ORDER BY id LIMIT 1", (sender,)).fetchone()

    def excerpt(self, text, limit=180):
        text = normalize((text or '').split('Sources:')[0]).strip()
        return text if len(text) <= limit else text[:limit].rstrip() + '…'

    def prompt(self, sender):
        row = self.pending(sender)
        if not row:
            return None
        _, rating, kind, matched = row
        subject = 'waiting notice' if kind == 'progress' else 'reply'
        answer = self.db.execute('SELECT answer FROM feedback_entries WHERE id=?',(row[0],)).fetchone()[0]
        question = ('👍 About the ' + subject + ': “' + self.excerpt(answer,120) + '”' if rating == 'positive' else '👎 About that ' + subject) + '\n\n'
        question += ('What did you like?' if rating == 'positive' else 'What should improve?')
        if matched not in {'exact', 'notice_only'}:
            question += " I couldn't uniquely match the message, so include which reply you mean."
        return question + ' Your next text will be saved as feedback. Send RESET to cancel.'

    def begin(self, sid, sender, rating, quote, now):
        candidates = []
        wanted = normalize(quote)
        for target_sid, outbound, question, answer in self.db.execute("SELECT sid,outbound_sid,body,reply FROM inbox WHERE sender=? AND state='sent' AND reply IS NOT NULL ORDER BY created DESC LIMIT 100", (sender,)):
            if normalize(answer) == wanted:
                candidates.append((target_sid,outbound,question,answer,'answer'))
        for target_sid, outbound, question, answer in self.db.execute("SELECT p.inbound_sid,p.outbound_sid,i.body,p.body FROM progress_notices p JOIN inbox i ON i.sid=p.inbound_sid WHERE i.sender=? ORDER BY i.created DESC LIMIT 100", (sender,)):
            if normalize(answer) == wanted:
                candidates.append((target_sid,outbound,question,answer,'progress'))
        match_status = 'exact' if len(candidates) == 1 else ('ambiguous' if candidates else 'unmatched')
        if len(candidates) == 1:
            target_sid,outbound,question,answer,kind = candidates[0]
        else:
            target_sid = outbound = question = None
            answer = quote
            kind = 'progress' if re.match(r'^(?:Searching|Responding)\.\.\.(?:\s|$)',wanted) else 'answer'
            if kind == 'progress':
                match_status = 'notice_only'
        self.db.execute('INSERT OR IGNORE INTO feedback_entries (reaction_sid,sender,rating,created,target_sid,target_outbound_sid,target_kind,match_status,question,answer,status) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                        (sid,sender,rating,now,target_sid,outbound,kind,match_status,question,answer,'pending'))
        return self.prompt(sender)

    def capture(self, sender, sid, body, now, media_count):
        row = self.pending(sender)
        if not row:
            return None
        if media_count or not body.strip() or len(body) > 1600:
            return 'Please send your feedback as text, under 1,600 characters. ' + self.prompt(sender)
        self.db.execute("UPDATE feedback_entries SET comment=?,comment_sid=?,completed=?,status='completed' WHERE id=?", (body,sid,now,row[0]))
        return 'Feedback saved. Thank you! 😄' + (' Back to chatting.' if not self.pending(sender) else '')

    def cancel(self, sender):
        self.db.execute("UPDATE feedback_entries SET status='cancelled' WHERE sender=? AND status='pending'", (sender,))
