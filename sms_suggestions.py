"""Bounded, occasional owner follow-ups from the same answer-model call."""
import re


CONVERSATION_INSTRUCTION = (
    ' Your previous assistant messages may include a suggested next question or an offer sent as a separate SMS.'
    ' Interpret the current user message in that conversational context, including short or informal replies.'
    ' When the user accepts a suggested question, answer that question directly with substantive information;'
    ' when they accept an offer, provide what you offered. Do not merely praise the question or repeat the original answer.'
    ' Respect refusals, changes of subject, and any new question or qualification in their reply.'
    ' Ask one short clarification only when the intended request is genuinely ambiguous.'
)


def eligible_question(body):
    if len(body.strip()) < 12 or re.match(r'^(?:convert|calculate|compute)\b',body,re.I):
        return False
    return bool(re.search(r'\b(?:why|how|explain|describe|what|which|tell me|search)\b',body,re.I))


def suggestion_instruction(enabled):
    if enabled:
        return (' For this reply, finish with ONE useful, specific question on a new line '
                'labeled "Next question:". It must be a question Andrew could ask next, under 110 characters, '
                'closely tied to your answer, probing a new detail rather than repeating the original question. Omit it only if no useful follow-up exists. '
                'Do not answer it or promise to investigate it. Avoid generic offers such as anything else or want more.')
    return ' Do not add suggested questions, follow-up offers, or a Next question section to this answer.'


OFFER = re.compile(r"(?:^|(?<=[.!?])\s+|(?<=[\U0001F1E6-\U0001FAFF\u2600-\u27BF\uFE0F])\s+)((?:would you like|do you want|want me to|want to know|want more|anything else|are you interested|let me know if|if you (?:want|need|would like|meant)|feel free to|you could also|you might also)\b.*)$", re.I | re.S)

OFFER_GLUE = set('would could should like want know more details detail examples example help information explanation deeper further different another anything else interested about with your this that these those their there please feel free ask just need meant also some let you the and for'.split())


def specific_offer(text):
    # An offer needs actual subject matter, rather than only invitation words.
    return bool(set(re.findall(r'[a-z]{4,}',text.lower())) - OFFER_GLUE)


def strip_generic_offers(text):
    text = re.sub(r"(?:^|(?<=[.!?])\s+|(?<=[\U0001F1E6-\U0001FAFF\u2600-\u27BF\uFE0F])\s+)let['’]s keep (?:the|our|this) conversation going[.!?]*\s*", '',text,flags=re.I)
    return OFFER.sub('',text).strip()


def split_suggestion(reply, allowed):
    # Small-model output is optional and validated; it never triggers retrieval.
    match=re.search(r'\bNext question\s*:\s*',reply,re.I)
    if not match:
        offer=OFFER.search(reply)
        answer=strip_generic_offers(reply)
        followup=offer[1].strip() if offer and allowed and len(offer[1].strip())<=160 and specific_offer(offer[1]) else ''
        return answer or "I couldn't finish that answer. Please try again.",followup
    answer=strip_generic_offers(reply[:match.start()].strip())
    if not answer:
        return "I couldn't finish that answer. Please try again.",''
    question=reply[match.end():].strip().strip('"“”')
    question=re.sub(r'\[\s*\d+(?:\s*[,;–-]\s*\d+)*\s*\]', '', question)
    question=re.sub(r'\s+([,.!?;:])',r'\1',question).strip()
    if (not allowed or not re.match(r'^(?:what|which|who|when|where|why|how|can|could|do|does|did|is|are|would|will|should)\b',question,re.I)
            or OFFER.search(question) or not question.endswith('?') or len(question)>110
            or question.count('?')!=1 or re.search(r'https?://|\b(?:reply STOP|anything else)\b',question,re.I)):
        return answer,''
    return answer,question
