"""Brinely multi-language builder.

English index.html is the single source of truth. This script:

  python i18n/build.py extract   -> writes i18n/en.json  (every translatable string, keyed by id)
  python i18n/build.py build     -> writes ta/ te/ ml/ hi/ index.html from i18n/<lang>.json
  python i18n/build.py missing   -> lists strings each language has not translated yet

Workflow after editing index.html: run `extract`, translate the new ids that `missing`
reports into each i18n/<lang>.json, then run `build`. Untranslated strings fall back to English.

Elements (and their children) marked translate="no" are left untouched.
"""
import hashlib
import html
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / 'index.html'
I18N = ROOT / 'i18n'
SITE = 'https://brinely.in/'

LANGS = {
    # code: (native name, og locale, Google font family, font css name)
    'ta': ('தமிழ்',   'ta_IN', 'Noto+Sans+Tamil:wght@400;500;600;700;800',     'Noto Sans Tamil'),
    'te': ('తెలుగు',   'te_IN', 'Noto+Sans+Telugu:wght@400;500;600;700;800',    'Noto Sans Telugu'),
    'ml': ('മലയാളം',  'ml_IN', 'Noto+Sans+Malayalam:wght@400;500;600;700;800', 'Noto Sans Malayalam'),
    'hi': ('हिन्दी',    'hi_IN', 'Noto+Sans+Devanagari:wght@400;500;600;700;800', 'Noto Sans Devanagari'),
}

INLINE = {'b', 'strong', 'em', 'i', 'u', 'br', 'small', 'sup', 'sub', 'mark'}
VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta',
        'source', 'track', 'wbr'}
SKIP_TAGS = {'script', 'style', 'svg', 'noscript'}
TEXT_ATTRS = {'placeholder', 'aria-label', 'alt', 'title'}
META_KEYS = {'description', 'og:title', 'og:description', 'twitter:title', 'twitter:description'}


def sid(text):
    return hashlib.sha1(text.encode('utf-8')).hexdigest()[:10]


class Tokenizer(HTMLParser):
    def __init__(self, src):
        super().__init__(convert_charrefs=False)
        self.src = src
        self.line_starts = [0]
        for m in re.finditer('\n', src):
            self.line_starts.append(m.end())
        self.toks = []

    def _pos(self):
        line, col = self.getpos()
        return self.line_starts[line - 1] + col

    def handle_starttag(self, tag, attrs):
        s = self._pos()
        self.toks.append(('start', tag, s, s + len(self.get_starttag_text()), dict(attrs)))

    def handle_startendtag(self, tag, attrs):
        s = self._pos()
        self.toks.append(('startend', tag, s, s + len(self.get_starttag_text()), dict(attrs)))

    def handle_endtag(self, tag):
        s = self._pos()
        self.toks.append(('end', tag, s, self.src.index('>', s) + 1, None))

    def handle_data(self, data):
        s = self._pos()
        self.toks.append(('data', None, s, s + len(data), None))

    def _ref(self):
        s = self._pos()
        m = re.compile(r'&#?[A-Za-z0-9]+;?').match(self.src, s)
        self.toks.append(('data', None, s, m.end(), None))

    def handle_entityref(self, name):
        self._ref()

    def handle_charref(self, name):
        self._ref()

    def _other(self, end_marker):
        s = self._pos()
        self.toks.append(('other', None, s, self.src.index(end_marker, s) + len(end_marker), None))

    def handle_comment(self, data):
        self._other('-->')

    def handle_decl(self, decl):
        self._other('>')

    def handle_pi(self, data):
        self._other('>')


def scan(src):
    """Return list of units: dict(kind, start, end, text, ...)"""
    t = Tokenizer(src)
    t.feed(src)
    t.close()
    units = []
    stack = []  # (tag, skip)
    run = []

    def skipping():
        return bool(stack) and stack[-1][1]

    def flush():
        if not run:
            return
        s, e = run[0][2], run[-1][3]
        raw = src[s:e]
        lead = len(raw) - len(raw.lstrip())
        trail = len(raw) - len(raw.rstrip())
        s, e = s + lead, e - trail
        raw = src[s:e]
        plain = re.sub(r'<[^>]+>', '', raw)
        plain = html.unescape(plain)
        if re.search(r'[A-Za-z]', plain):
            parent = stack[-1][0] if stack else None
            units.append({'kind': 'text', 'start': s, 'end': e, 'text': raw, 'parent': parent,
                          'parent_tok': stack[-1][2] if stack else None})
        run.clear()

    for tok in t.toks:
        kind, tag, s, e, attrs = tok
        skip = skipping()
        if kind == 'data':
            if not skip:
                run.append(tok)
            continue
        if kind in ('start', 'startend', 'end') and tag in INLINE and not skip:
            run.append(tok)
            if kind == 'start' and tag not in VOID:
                stack.append((tag, skip, tok))
            elif kind == 'end':
                while stack and stack[-1][0] != tag:
                    stack.pop()
                if stack:
                    stack.pop()
            continue
        flush()
        if kind in ('start', 'startend'):
            this_skip = skip or tag in SKIP_TAGS or (attrs.get('translate') == 'no')
            if not this_skip:
                tag_text = src[s:e]
                for a, v in attrs.items():
                    if v is None:
                        continue
                    want = a in TEXT_ATTRS or (
                        tag == 'meta' and a == 'content' and
                        (attrs.get('name') in META_KEYS or attrs.get('property') in META_KEYS))
                    if want and re.search(r'[A-Za-z]', v):
                        m = re.search(r'\s%s\s*=\s*"([^"]*)"' % re.escape(a), tag_text)
                        if m:
                            units.append({'kind': 'attr', 'start': s + m.start(1), 'end': s + m.end(1),
                                          'text': m.group(1)})
            if kind == 'start' and tag not in VOID:
                stack.append((tag, this_skip, tok))
        elif kind == 'end':
            while stack and stack[-1][0] != tag:
                stack.pop()
            if stack:
                stack.pop()
    flush()
    return units


def ui_strings(src):
    m = re.search(r'^const UI = (\{.*\});$', src, re.M)
    return json.loads(m.group(1)) if m else {}


def extract():
    src = SRC.read_text(encoding='utf-8')
    out = {}
    for u in scan(src):
        out.setdefault(sid(u['text']), u['text'])
    for k, v in ui_strings(src).items():
        out['ui.' + k] = v
    (I18N / 'en.json').write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'en.json: {len(out)} strings')


def load(lang):
    f = I18N / f'{lang}.json'
    return json.loads(f.read_text(encoding='utf-8')) if f.exists() else {}


def tags_of(s):
    return sorted(re.findall(r'</?\s*([a-z]+)', s))


def build_lang(src, units, lang):
    name, locale, gfont, fontname = LANGS[lang]
    tr = load(lang)
    missing, tagwarn = [], []
    edits = []
    for u in units:
        key = sid(u['text'])
        t = tr.get(key)
        if not t:
            missing.append(key)
            continue
        if u['kind'] == 'attr':
            t = re.sub(r'<[^>]+>', '', t).replace('"', '&quot;')
        elif tags_of(t) != tags_of(u['text']):
            tagwarn.append(key)
        edits.append((u['start'], u['end'], t))
        # keep English <option> values so forms / leads / WhatsApp stay readable for the team
        if u['kind'] == 'text' and u['parent'] == 'option':
            ptok = u['parent_tok']
            if 'value' not in ptok[4]:
                value = html.unescape(re.sub(r'<[^>]+>', '', u['text'])).strip()
                edits.append((ptok[3] - 1, ptok[3] - 1, ' value="%s"' % html.escape(value, quote=True)))
    out = src
    for s, e, t in sorted(edits, key=lambda x: (x[0], x[1]), reverse=True):
        out = out[:s] + t + out[e:]

    # UI strings in JS
    ui = ui_strings(src)
    ui_tr = {k: tr.get('ui.' + k) or v for k, v in ui.items()}
    out = re.sub(r'^const UI = \{.*\};$',
                 lambda m: 'const UI = ' + json.dumps(ui_tr, ensure_ascii=False) + ';', out, count=1, flags=re.M)

    # document-level tweaks
    out = out.replace('<html lang="en">', f'<html lang="{lang}">', 1)
    out = out.replace(f'<link rel="canonical" href="{SITE}">', f'<link rel="canonical" href="{SITE}{lang}/">', 1)
    out = out.replace(f'<meta property="og:url" content="{SITE}">', f'<meta property="og:url" content="{SITE}{lang}/">', 1)
    out = out.replace('<meta property="og:locale" content="en_IN">', f'<meta property="og:locale" content="{locale}">', 1)
    out = out.replace('<span class="lang-cur" translate="no">English</span>',
                      f'<span class="lang-cur" translate="no">{name}</span>', 1)
    out = out.replace(' aria-current="page">English</a>', '>English</a>')
    out = out.replace(f'hreflang="{lang}" lang="{lang}">', f'hreflang="{lang}" lang="{lang}" aria-current="page">')

    # relative links/assets now live one folder deeper
    out = re.sub(r'(\s(?:href|src)=")(?!#|https?:|mailto:|tel:|/|data:|javascript:|\.\./)([^"]*)"',
                 lambda m: m.group(1) + '../' + (m.group(2) if m.group(2) not in ('./', '') else '') + '"', out)

    # script font + calmer typography for Indic scripts
    head_add = f'''<link href="https://fonts.googleapis.com/css2?family={gfont}&display=swap" rel="stylesheet">
<style>
body,button,input,select,textarea{{font-family:'Inter','{fontname}',sans-serif}}
h1,h2,h3,.sec-h,.step-title,.sp-h,.cta-h,.hc-h,.prod-h{{font-family:'DM Serif Display','{fontname}',serif;line-height:1.35}}
.eyebrow,.step-time,.step-label,.prod-tag,.hero-tag,.form-label,.sp-badge,.hatch-badge{{letter-spacing:.02em!important}}
</style>
'''
    out = out.replace('</head>', head_add + '</head>', 1)

    d = ROOT / lang
    d.mkdir(exist_ok=True)
    (d / 'index.html').write_text(out, encoding='utf-8', newline='')
    return missing, tagwarn


def build():
    src = SRC.read_text(encoding='utf-8')
    units = scan(src)
    for lang in LANGS:
        missing, tagwarn = build_lang(src, units, lang)
        msg = f'{lang}/index.html built'
        if missing:
            msg += f' — {len(set(missing))} strings still English (run `missing`)'
        if tagwarn:
            msg += f' — {len(tagwarn)} strings with changed tags: {", ".join(tagwarn[:5])}'
        print(msg)


def missing():
    en = json.loads((I18N / 'en.json').read_text(encoding='utf-8'))
    for lang in LANGS:
        tr = load(lang)
        miss = [k for k in en if k not in tr]
        print(f'{lang}: {len(miss)} missing' + (': ' + ', '.join(miss[:20]) if miss else ''))


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'build'
    {'extract': extract, 'build': build, 'missing': missing}[cmd]()
