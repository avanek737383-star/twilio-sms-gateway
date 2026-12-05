"""Owner-only display guarantees and conservative conversational acknowledgements."""
import re
import zlib

EMOJI = re.compile('[\U0001F1E6-\U0001FAFF\u2600-\u27BF]')


_EMOJI_VARIETY=('🙂','😊','👍','✨','💡','😄','🌟')


def format_examples(text):
    # The model may ignore paragraph instructions; preserve a visible blank line
    # before labeled examples without splitting ordinary "for example" prose.
    text = re.sub(r'\s+(?:For\s+)?(Examples?\s*:)\s*',
                  lambda match: '\n\n'+match[1].split(':')[0].strip().capitalize()+': ',
                  text, flags=re.I).strip()
    return re.sub(r'(?<=[.!?])\s+For\s+(?:example|instance)[,:]?\s+',
                  '\n\nExample: ',text,flags=re.I)


def one_sentence_requested(body):
    return bool(re.search(r'\b(?:one|single|1)\s+sentence\b',body,re.I)
                and not re.search(r'\b(?:not|more than)\s+(?:just\s+)?(?:one|a single|1)\s+sentence\b',body,re.I))


def apply_sentence_request(body,text):
    if not one_sentence_requested(body):return text
    for match in re.finditer(r'[.!?]+["\u201d\u2019)\]]*(?=\s|$)',text):
        sentence=text[:match.end()].strip()
        if match[0].startswith('..') or re.search(r'\b(?:Mr|Mrs|Ms|Dr|Prof|St|vs|etc|e\.g|i\.e)\.$',sentence,re.I):
            continue
        return sentence
    return text


def acknowledgement(body, history):
    if not history or '?' in body:
        return None
    match=re.fullmatch(r'(?:oh+|ah+|aha)[,! ]+([\w\s’\'-]{1,50})[.!]*',body.strip(),re.I)
    if not match:
        return None
    words=re.findall(r"[a-z]+",match[1].lower())
    if not words or len(words)>4 or any(w in {'what','why','how','when','where','explain','search','define'} for w in words):
        return None
    earlier=' '.join(m['content'] for m in history if isinstance(m.get('content'),str)).lower()
    if all(w in {'okay','ok','right','got','it','yeah','yes','so'} or re.search(r'\b'+re.escape(w)+r'\b',earlier) for w in words):
        return 'Right 🙂'
    return None


def ensure_emoji(text, limit, length, shorten):
    # Sources stay last, and their reserved budget is never consumed by the emoji.
    body,sep,footer=text.partition('\n\nSources: ')
    if EMOJI.search(body):
        return text
    suffix=' '+_EMOJI_VARIETY[zlib.crc32(body.encode('utf-8'))%len(_EMOJI_VARIETY)]
    budget=limit-length(sep+footer)-length(suffix)
    return shorten(body,budget)+suffix+sep+footer


def vary_emoji(text, last_emoji):
    """Return (text, emoji_used). The model settles on one favorite emoji
    (Dec 3, 2026: the grinning face in reply after reply), and the
    deterministic ensure_emoji fallback can repeat it too. When this
    reply's decorative emoji is the same one the previous owner reply
    used, swap every occurrence in the body for a different variety-set
    emoji. Only variety-set emojis (plus the grinning face itself) are
    eligible, so meaningful markers such as the feedback thumbs are
    never rewritten. The Sources footer is left untouched."""
    body,sep,footer=text.partition('\n\nSources: ')
    match=EMOJI.search(body)
    if not match:
        return text,last_emoji
    current=match.group(0)
    if current!=last_emoji or (current not in _EMOJI_VARIETY and current!='😀'):
        return text,current
    choices=[emoji for emoji in _EMOJI_VARIETY if emoji!=current]
    replacement=choices[zlib.crc32(body.encode('utf-8'))%len(choices)]
    return body.replace(current,replacement)+sep+footer,replacement
