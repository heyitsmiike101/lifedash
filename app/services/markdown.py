"""A small, safe markdown renderer for note bodies.

Why not a library: the Docker image pins its dependencies in an explicit layer
(see the Dockerfile) and this app has deliberately stayed at zero optional
dependencies. The subset a captured note actually uses -- headings, emphasis,
code, links, images, three kinds of list, quotes, rules -- is small enough to
own, and owning it means the escaping rules are ours rather than a config flag
on somebody else's parser.

The security posture is the point of the design: **everything is escaped first**
and only then are the markdown constructs turned into tags. There is no path by
which a note body can emit an attribute or an element this module did not
construct itself, and URLs are scheme-checked before they land in an href or a
src. A note is written by the person reading it, but it can also be posted by an
agent over the API, and an agent that pasted a page it found on the internet
into a note should not be able to script this dashboard.
"""

from __future__ import annotations

import html
import re
# Aliased: render() already has a local `quote` (the blockquote match), and a
# nested function reading the module-level name would instead close over that
# one -- which is None on most lines.
from urllib.parse import quote as urlquote

# http/https for links people paste, and the app's own /media/ for uploads.
# Everything else -- javascript:, data:, vbscript: -- renders as plain text,
# which is the honest failure: the note still reads correctly, it just isn't a
# link. Relative paths starting with / are ours by definition.
_SAFE_URL = re.compile(r"^(https?://|/|mailto:|#)", re.IGNORECASE)

_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_TASK = re.compile(r"^(\s*)[-*+]\s+\[([ xX])\]\s+(.*)$")
_ORDERED = re.compile(r"^(\s*)(\d+)[.)]\s+(.*)$")
_QUOTE = re.compile(r"^>\s?(.*)$")
_RULE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
_FENCE = re.compile(r"^\s*```(\w*)\s*$")
# A backslash immediately before a line-start trigger character escapes it into
# plain text. Added FOR the WYSIWYG editor: typed text that happens to start
# with "#" or "-" must round-trip as that literal text, not be reinterpreted as
# a heading or a bullet the next time the note is rendered. The serializer that
# builds markdown from the editor's DOM (notes.js) emits this escape whenever a
# paragraph's text would otherwise collide with a block trigger.
#
# The class covers every character that can START a block here, which includes
# digits ("1. text" as a plain sentence) and "_" (the ___ rule). Leaving those
# out meant the serializer could emit a "\1. text" this could not decode, and
# the backslash would have shown up in the rendered note.
_ESCAPED_LINE_START = re.compile(r"^\\([#\-*+>`_\d])")

# The same idea in the middle of a line. "2 \* 3" has to render as "2 * 3", not
# start an emphasis run that swallows the rest of the sentence. The editor's
# serializer escapes exactly this set on the way in (notes_serialize.js
# INLINE_ESCAPE); the set decoded here is wider on purpose, because markdown
# written by hand or by an agent over the API may escape any of CommonMark's
# punctuation and none of it should reach the reader as a backslash.
#
# "@" rides along for the same reason "#" does: it is what starts a marker
# this module gives special treatment to (_MENTION below, "@claude"), and
# "\@claude" has to stay the literal text it looks like rather than becoming
# one. Stashing it here, before _MENTION ever runs, is what makes that true --
# by the time the mention pass looks for "@claude" text, an escaped "@" has
# already left the string.
_ESCAPED_INLINE = re.compile(r"\\([\\`*~\[\]()#!+.>_@-])")

# The title is matched as &quot; rather than as a quote character because
# _inline html.escapes the whole line BEFORE any of these patterns run. Written
# as \" these matched nothing at all, which made the title-building code below
# unreachable: `[text](url "title")` fell through and rendered as literal text.
_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+&quot;(.*?)&quot;)?\)")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)(?:\s+&quot;(.*?)&quot;)?\)")
# A bare URL in prose. The lookbehind keeps this out of markup already built
# above it (the `"` of an href, the `>` that opens a link's visible text) and
# `\b` refuses "xhttps://". Where the URL ENDS is decided by _split_url_tail
# below, not by this class -- see its comment; this pattern deliberately runs
# to the next whitespace (quotes and angle brackets excepted, which can only
# be attribute delimiters at this point) and lets the tail rule hand back
# whatever punctuation the sentence, not the address, owns.
#
# `(` is no longer refused before the URL: "(https://example.com)" is how a
# person parenthesises a citation, and it used to render as plain text with
# no link in it at all. A `[label](url)` has already become an anchor by the
# time this runs -- except one whose opener was ESCAPED ("\[not a link](…)",
# the shape test_phase35's escaping test pins, and what the serializer used
# to store for a hand-typed link) or is otherwise malformed: `](` right
# before the URL is link syntax whether or not it parsed, and a URL sitting
# in a link's own parentheses is never autolinked on its own. notes.js's
# linkifyTyped refuses the same `](` (see its own comment) so the live and
# rendered answers stay the same.
# Not after `="` (an attribute) nor `">` (the label of an <a> the explicit
# link pass already built) nor `](` (explicit link syntax) -- but a URL right
# after `<s>` or `<strong>` IS still an address to link, so a bare `>` is not
# enough on its own to stop the match; the quote before it is what marks a
# tag that owns a URL.
_BARE_URL = re.compile(r"(?<![\"=])(?<!\">)(?<!\]\()\bhttps?://[^\s<>\"']+")

# Slice 15D: the characters a URL sheds from its end when it sits in a
# sentence. "see https://example.com." is a sentence ending in a period, not
# a link to a host called "example.com."; the same for a comma, a colon, a
# question mark and a closing quote (which, after html.escape, is an entity).
# A closing `)` is shed only when the URL has no `(` of its own to pair it
# with, so "(https://example.com)" ends at the "m" while Wikipedia's
# "https://en.wikipedia.org/wiki/Foo_(bar)" keeps its parenthesised title.
# This is CommonMark's GFM autolink rule, and the same rule is applied live
# by notes.js's linkifyTyped (its TYPED_URL / splitUrlTail) -- the two MUST
# agree, because a link that ends in one place while typing and another on
# the next render is content the closed vocabulary cannot round-trip.
# The emphasis delimiters ride along in the tail too. `~~https://x/y~~` is
# a struck-through address, not an address ending in two tildes -- and
# taking them into the href is how one autosave turned into
# `~~\~\~https://...~~` and an unclosed <s> that struck everything after it
# (note 108 on the owner's host, 2026-09-14): the autolink pass ran first and
# swallowed the closing `~~`, then _STRIKE matched from the opening `~~` to
# the first `~~` it could find, which was inside the <a href>.
_URL_TAIL_PUNCT = ".,:;!?~*_"
_URL_TAIL_ENTITIES = ("&quot;", "&#x27;", "&#39;")
_URL_HAS_HOST = re.compile(r"^https?://[^\s/]", re.IGNORECASE)


def _split_url_tail(url: str) -> tuple[str, str]:
    """Split a candidate bare URL into (url, tail): the address, and the
    sentence punctuation that was riding on the end of it."""
    tail = ""
    while url:
        # Entities first: `&quot;` ends in a `;` that the punctuation rule
        # would otherwise peel off on its own and leave `&quot` behind. An
        # `&amp;` at the very end is a literal `&` the address owns, not a
        # sentence's semicolon, so it stops the walk.
        ent = next((e for e in _URL_TAIL_ENTITIES if url.endswith(e)), None)
        if ent is not None:
            tail = ent + tail
            url = url[: -len(ent)]
            continue
        if url.endswith("&amp;"):
            break
        if url[-1] in _URL_TAIL_PUNCT:
            tail = url[-1] + tail
            url = url[:-1]
            continue
        if url.endswith(")") and url.count("(") < url.count(")"):
            tail = ")" + tail
            url = url[:-1]
            continue
        break
    return url, tail


_CODE = re.compile(r"`([^`]+)`")
# Bold-italic before bold, or the non-greedy _BOLD would take "**" + "*x" and
# leave a stray asterisk outside the tag it just built.
_BOLD_ITALIC = re.compile(r"\*\*\*((?:[^<>]|<[^<>]*>)+?)\*\*\*")
_BOLD = re.compile(r"\*\*((?:[^<>]|<[^<>]*>)+?)\*\*")
_ITALIC = re.compile(r"(?<![\*\w])\*(?!\s)((?:[^*<>]|<[^<>]*>)+?)(?<!\s)\*(?!\*)")
# `(?:[^<>]|<[^<>]*>)` rather than `.`: earlier passes have already built
# <a>/<code>/<strong> tags, and a delimiter pair may CONTAIN a whole tag but
# must never straddle one -- a match that opens in text and closes inside an
# attribute produces HTML no parser and no serializer can read back. A tag
# is consumed as one unit, so a "~~" inside an href can never close a
# strike. Same guard on the bold and italic patterns above.
_STRIKE = re.compile(r"~~((?:[^<>]|<[^<>]*>)+?)~~")
# A tag starts with a LETTER. Digits-first would swallow the tail of an escaped
# HTML entity -- html.escape turns a pasted &#128077; into &amp;#128077;, whose
# "#128077" then matched and became a phantom tag named after a thumbs-up.
_TAG = re.compile(r"(?<![\w&#])#([a-z][a-z0-9_-]{0,31})\b", re.IGNORECASE)

# The other half of the "#" alphabet: a run of DIGITS is a note's own id, the
# number already stamped on every tile as "#47" and dereferenced by the deep
# link "/notes?note=47". Typing the number should be as good as pasting that
# link. Same boundary style as _TAG (no word char, "&" or "#" immediately
# before, so "x#47" and an escaped HTML entity's tail both refuse to match),
# and the same trailing \b, which is what keeps "#47a" -- a run that is not
# actually the id "47" -- from matching a truncated prefix of itself: a digit
# run backtracking down to fewer digits still sits next to another digit or
# letter, and \b never holds between two word characters.
#
# Capped at six digits on purpose, not merely because that happens to be
# generous: a longer run is someone's phone number or a year, not an id this
# app has ever handed out, and \b's refusal to hold mid-run means a 7-digit
# number is left alone in full rather than linking its first six digits.
#
# _TAG's own comment explains why a tag needs a LETTER first: html.escape
# turns a pasted &#128077; into &amp;#128077;, and digit-first matching would
# read its tail as a tag named "128077". A note ref is digit-first BY
# DEFINITION, so it cannot dodge that collision the same way -- (?<!amp;)
# excludes it directly instead, refusing to start right after the escaped
# tail of an "&" that used to sit next to this "#". Confirmed by
# test_an_html_entity_is_not_read_as_a_tag in test_phase21_markdown_safety.py,
# which already covered this for #tag and caught the ref pass reopening it.
_NOTE_REF = re.compile(r"(?<!amp;)(?<![\w&#])#(\d{1,6})\b")

# "@handle" -- an owner-approved hook that started life as the literal
# "@claude" (an external agent in an AI agent on the LAN noticing and answering; see
# the "Talking in notes" section of docs_content.py) and was generalised for
# the feed (Phase 2, "Talking on the feed"): any actor handle an agent or the owner
# might mention, not one hardcoded name. This module's only job is to render
# it visibly and let it round-trip -- resolving WHO it names (does the handle
# belong to a real actor?) is a services/posts.py job, because a renderer with
# no session has no database to check one against; an unknown handle still
# renders as the span below, exactly as an unknown note id (_NOTE_REF above)
# does.
#
# The "resolved" bookkeeping for notes' own "@claude" hook is entirely
# IN-BODY, not schema: a marker followed by a literal space and a checkmark
# (U+2713) is resolved, everything else is open -- unchanged by the
# generalisation, and still the only meaning "✓" carries here. Word-bounded on
# both ends so "agent@claude.example.com" and "@claudex" are left alone.
# Still case-INSENSITIVE, the one piece of the old @claude-only pattern kept
# on purpose: an actor's own handle is always lowercase (see
# services/actors.py::clean_handle), but the person or agent TYPING a mention
# should not have to remember that -- "@the owner" and "@owner" resolve to the same
# actor, exactly as "@Claude" and "@claude" always have. Every reader of the
# captured handle (services/posts.py::_after_write, notes.py's own
# _count_mentions below) lowercases it before comparing. And matched on
# prose only (see
# where this runs, below the <a>/<img> stash, same as _TAG and _NOTE_REF) so
# it can't fire inside a URL. app/services/notes.py::_MENTION is a second copy
# of this same grammar over raw (unescaped, un-stashed) markdown source, for
# the notes mentions listing -- the two have no code to share, only a pattern
# to keep in step. Notes' own listing still only cares about the handle
# "claude" (see notes.py::_count_mentions); the feed cares about all of them.
_MENTION = re.compile(r"(?<![\w@])@([a-z0-9_-]{2,32})(?: ✓)?(?!\w)", re.IGNORECASE)

# Inline code is pulled out before the emphasis passes and put back after, so
# `**not bold**` inside backticks stays literal. Sentinel is a character
# sequence that cannot survive html.escape from user input.
_SENTINEL = "\x00CODE{}\x00"
# The same shape, for asking "does this string still hold one?" -- see the
# attachment chip, which must not let a stashed fragment reach an attribute.
_SENTINEL_ANY = re.compile("\x00CODE\\d+\x00")


def _safe_url(url: str) -> str | None:
    url = url.strip()
    return url if _SAFE_URL.match(url) else None


def _inline(text: str, *, link_tags: bool = True, tag_base: str = "/notes") -> str:
    """Escape, then apply inline markdown. Order matters and is load-bearing."""
    text = html.escape(text, quote=True)

    stash: list[str] = []

    def _stash(html_fragment: str) -> str:
        stash.append(html_fragment)
        return _SENTINEL.format(len(stash) - 1)

    # An escaped character is put beyond the reach of EVERY pass below, itself
    # included: the literal is parked in the stash and only the sentinel travels
    # through the emphasis, link and tag passes. That is what makes "\*" inert
    # rather than merely unpaired, and it consumes the backslash, which exists
    # to tell this parser "don't" and has no business being rendered.
    text = _ESCAPED_INLINE.sub(lambda m: _stash(m.group(1)), text)

    def _stash_code(match: re.Match[str]) -> str:
        return _stash(f"<code>{match.group(1)}</code>")

    text = _CODE.sub(_stash_code, text)

    def _img(match: re.Match[str]) -> str:
        url = _safe_url(match.group(2))
        if url is None:
            return match.group(0)
        alt = match.group(1)
        title = f' title="{match.group(3)}"' if match.group(3) else ""
        return f'<img src="{url}" alt="{alt}"{title} loading="lazy">'

    def _a(match: re.Match[str]) -> str:
        url = _safe_url(match.group(2))
        if url is None:
            return match.group(0)
        title = f' title="{match.group(3)}"' if match.group(3) else ""
        # A link to our own /media that isn't an image is a file somebody
        # dropped on the note. Styled as a chip rather than a sentence of blue
        # text: an attachment is a thing you grab, and it should look like one
        # sitting in the middle of a paragraph. `download` so a PDF saves
        # instead of taking over the tab.
        #
        # `download` CARRIES A NAME. A bare `download` means "save it, and name
        # it from the URL" -- and the URL is the random storage token, so every
        # attachment saved as qv3OZWL3xwVEeiuoePlpJw.pdf. The link text is the
        # original filename (the uploader puts it there), so it is also the
        # right name to save under. The /media route states the same name in a
        # Content-Disposition, which is authoritative and wins where both are
        # present; this is what answers when the asset row has gone missing.
        if url.startswith("/media/"):
            # contenteditable=false so the chip behaves as ONE object in the
            # editor: backspace removes the attachment rather than eating its
            # filename a letter at a time. A freshly-dropped chip has always had
            # this (notes.js builds it); one that came back from a save did not,
            # so the same attachment behaved differently after reopening a note.
            # Inert on a read-only tile.
            # The label is already escaped text at this point, but it is
            # about to sit inside an attribute rather than between tags, so it
            # is escaped again for quotes. An empty label falls back to the
            # bare attribute -- download="" means "no name", which is worse
            # than letting the URL answer.
            # A label that still holds a stash sentinel is a label with an
            # escaped character or a code span in it. The sentinel is replaced
            # after this function returns, which would drop its contents into
            # the ATTRIBUTE rather than into the text -- so such a label does
            # not get to name the file, and the route's own header answers
            # instead. Rare, and cheaper than reasoning about it.
            label = match.group(1)
            named = "download"
            if label and _SENTINEL_ANY.search(label) is None:
                clean = html.unescape(label).strip()
                if clean:
                    named = f'download="{html.escape(clean, quote=True)}"'
            return (
                f'<a class="note-attachment" href="{url}" {named} '
                f'contenteditable="false"{title}>'
                f"{match.group(1)}</a>"
            )
        return (
            f'<a href="{url}" target="_blank" rel="noopener noreferrer"{title}>'
            f"{match.group(1)}</a>"
        )

    text = _IMAGE.sub(_img, text)
    text = _LINK.sub(_a, text)
    def _bare(match: re.Match[str]) -> str:
        url, tail = _split_url_tail(match.group(0))
        # "https://." is a scheme and a full stop, not an address: once the
        # tail is peeled off nothing may be left but the scheme.
        if not _URL_HAS_HOST.match(url):
            return match.group(0)
        return f'<a href="{url}" target="_blank" rel="noopener noreferrer">{url}</a>{tail}'

    # Emphasis BEFORE the bare-URL pass, and the emphasis patterns refuse to
    # cross a tag boundary. The other order is how note 108 got corrupted
    # (2026-09-14): the autolink took "~~" into the href, then _STRIKE
    # matched from the opening "~~" to the one now sitting inside the <a>,
    # and the editor was handed <a href="...</s>"> with an unclosed <s> that
    # struck every line after it -- and each autosave added a layer. This
    # way "~~https://x/y~~" becomes <s>https://x/y</s> first and the address
    # is then linked inside the <s>, which is what a struck-through link is.
    text = _BOLD_ITALIC.sub(r"<strong><em>\1</em></strong>", text)
    text = _BOLD.sub(r"<strong>\1</strong>", text)
    # <s>, not <del>. Both mean struck through and the serializer reads either,
    # but the EDITOR's strikethrough command only knows how to add and remove
    # <s>/<strike> -- so against a <del> it could turn strikethrough on and
    # never off again: the button toggled, the text stayed struck, and the next
    # word typed was struck too. Semantically <s> is the better fit anyway:
    # "no longer accurate", not "deleted from the document".
    text = _STRIKE.sub(r"<s>\1</s>", text)
    text = _ITALIC.sub(r"<em>\1</em>", text)

    text = _BARE_URL.sub(_bare, text)

    if link_tags:
        # The tag pass has to run over the PROSE only. Running it over the whole
        # string rewrote the fragment inside a generated href --
        #   href="https://example.com/<a ...>#section</a>"
        # -- which is broken markup and a link that no longer goes where it says.
        # So the tags built above are stashed exactly like inline code, the pass
        # runs, and they come back untouched.
        # The WHOLE element, not just its opening tag: a bare URL renders as
        # <a href="...">https://example.com/#section</a>, and the fragment in the
        # visible text would otherwise be rewritten too, nesting an <a> in an <a>.
        for match in reversed(list(re.finditer(r"<a\b[^>]*>.*?</a>|<img\b[^>]*>", text))):
            stash.append(match.group(0))
            text = (
                text[: match.start()]
                + _SENTINEL.format(len(stash) - 1)
                + text[match.end() :]
            )
        text = _TAG.sub(
            lambda m: f'<a class="note-inline-tag" href="{tag_base}?tag={m.group(1).lower()}">'
                      f"#{m.group(1)}</a>",
            text,
        )

        # #47 -> a link to note 47, ALWAYS at /notes, never at tag_base. A #tag
        # written in a post has to filter the post feed it was typed on -- see
        # tag_base above -- but a note's id is not relative to where somebody
        # typed it. Nobody writes #47 in a post meaning "post 47" (posts have
        # never had a #id notation of their own), and a reference to note 47 is
        # the same note whichever wall it was mentioned from.
        #
        # Reuses note-inline-tag rather than a class of its own: the
        # serializer's tag branch (notes_serialize.js, the `hasClass(child,
        # "note-inline-tag")` check) already hands back an anchor's textContent
        # verbatim for that class, and "#47" IS this element's entire
        # textContent -- so the round trip is free, with no serializer change
        # and no new case for it to keep in step with this one. note-ref rides
        # alongside so a stylesheet can still tell the two apart without
        # walking into the href to find out.
        #
        # contenteditable=false for the same reason the attachment chip has
        # it (see _a() above): the id is one atomic object to the editor, not
        # four characters backspace eats one at a time.
        #
        # Deliberately unchecked against the database: render() is a pure
        # function with no session to check one against, and an id that does
        # not exist YET may exist tomorrow -- this module has no way to know,
        # and would be wrong to guess. /notes?note=<bad id> is already handled
        # gracefully by the notes page (the id is simply older, or newer, than
        # any note there), so a link that currently 404s inside the app is not
        # a link this renderer needs to protect anyone from.
        text = _NOTE_REF.sub(
            lambda m: f'<a class="note-inline-tag note-ref" '
                      f'href="/notes?note={m.group(1)}" contenteditable="false">'
                      f"#{m.group(1)}</a>",
            text,
        )

        # A span, not a link -- there is nowhere for "@handle" to navigate to
        # (a profile page is Phase 2 UI, not this renderer's business).
        # contenteditable=false for the same reason a note-ref gets it: the
        # marker is one atomic object to the editor, not seven characters
        # backspace eats one at a time. The whole matched text (m.group(0),
        # already through html.escape above) becomes the span's entire
        # textContent, which is what lets notes_serialize.js's generic
        # "unknown wrapper, serialize its children" fallback hand it back
        # verbatim with no dedicated branch of its own -- the same free ride
        # note-ref gets from note-inline-tag, by a different mechanism (there
        # textContent equals a class the serializer already recognises; here
        # textContent equals the literal source text, so nothing needs to
        # recognise anything). data-handle carries the captured handle
        # (already restricted to [a-z0-9_-] by the pattern itself, so it needs
        # no separate attribute-escaping) for the UI to resolve against an
        # actor -- an attribute, not a class, because it is DATA about this
        # one mention rather than a shared shape a stylesheet selects on.
        text = _MENTION.sub(
            lambda m: (
                f'<span class="ai-mention{" is-answered" if m.group(0).endswith("✓") else ""}"'
                f' data-handle="{m.group(1)}" contenteditable="false">{m.group(0)}</span>'
            ),
            text,
        )

    # BACKWARDS, and that is the whole of it. The tag pass above stashes each
    # finished <a> element -- and an element stashed late can CONTAIN a
    # sentinel stashed early, because its label went through the escape and
    # code passes first. Restoring forwards replaced the inner sentinel while
    # it was still hidden inside an entry the loop had not reached yet, and
    # then walked past it: a note reading "[re\*port.pdf](...)" or a link
    # label with `code` in it rendered a raw \x00CODE0\x00 into the page.
    #
    # Going backwards, a wrapper is always put back before the things inside
    # it, and an entry can only ever hold sentinels with a LOWER index than
    # its own -- it was built from text that existed before it was appended --
    # so one pass is provably enough.
    for i in range(len(stash) - 1, -1, -1):
        text = text.replace(_SENTINEL.format(i), stash[i])
    return text


def extract_tags(body: str) -> list[str]:
    """Inline #tags, lowercased and de-duplicated in first-seen order.

    Typing the tag where you mean it beats a separate tag field you have to
    remember to fill in, so the composer's tag input and the body agree: both
    feed the same list.
    """
    seen: list[str] = []
    in_code = False
    for line in (body or "").splitlines():
        if _FENCE.match(line):
            in_code = not in_code
            continue
        if in_code:
            continue
        # Blank out inline code AND urls before scanning. A fragment is not a
        # tag: "see https://example.com/#frag" was filing the note under "frag",
        # which then showed up as a real tag in the sidebar and the filters.
        scannable = re.sub(r"`[^`]+`", " ", line)
        scannable = re.sub(r"\bhttps?://\S+", " ", scannable)
        scannable = re.sub(r"\]\([^)]*\)", " ", scannable)   # markdown link/image targets
        for match in _TAG.finditer(scannable):
            tag = match.group(1).lower()
            if tag not in seen:
                seen.append(tag)
    return seen


def extract_mentions(body: str) -> list[str]:
    """Every @handle mentioned in `body`, lowercased and de-duplicated in
    first-seen order -- the raw-markdown-source counterpart of extract_tags()
    above, for services/posts.py::_after_write to resolve against actors.

    Same fenced-code skip and inline-code blank-out as extract_tags(), plus
    blanking a literal "\\@" the same way notes.py's own mention counter
    does, so a marker somebody deliberately escaped is never read as a real
    one. The trailing " ✓" _MENTION also matches is irrelevant here -- a
    post's mentions are about WHO was named, not whether Notes' own
    resolved-marker convention was used on them -- so it is left in the
    match and stripped away for free by only reading group(1).
    """
    seen: list[str] = []
    in_code = False
    for line in (body or "").splitlines():
        if _FENCE.match(line):
            in_code = not in_code
            continue
        if in_code:
            continue
        scannable = re.sub(r"`[^`]+`", " ", line)
        scannable = re.sub(r"\\@", "  ", scannable)
        for match in _MENTION.finditer(scannable):
            handle = match.group(1).lower()
            if handle not in seen:
                seen.append(handle)
    return seen


# A paragraph that is nothing but one URL. That -- and only that -- is what
# becomes a preview card: a link dropped on its own line is somebody SHOWING you
# a page, while a link inside a sentence is a citation, and turning every
# citation into a picture would bury the sentence it belongs to.
#
# "Nothing but one URL" is judged by the same tail rule _inline's bare-URL
# pass uses (_split_url_tail): a line reading "https://example.com." is a
# link and a full stop, so it takes the inline road and comes out as an
# anchor followed by the period -- not as a card for a host that does not
# exist. The raw text here is unescaped (the card escapes it itself below),
# so the entity forms in the tail rule simply never match.
_LONE_URL = re.compile(r"^https?://[^\s<>\"']+$")


def _is_lone_url(text: str) -> bool:
    if not _LONE_URL.match(text):
        return False
    url, tail = _split_url_tail(text)
    return not tail and bool(_URL_HAS_HOST.match(url))


# ------------------------------------------------------------------- tables
#
# Pipe tables, the shape everybody already types. Deliberately strict about
# what counts as one: a line with a pipe in it is very often just a line with a
# pipe in it, and turning prose into a table because somebody wrote "a | b" is
# worse than not having tables at all. The delimiter row is what makes it a
# table, and its cell count has to match the header's.

# A delimiter cell: --- with optional colons for alignment.
_DELIM_CELL = re.compile(r"^\s*:?-{1,}:?\s*$")
# Wider than a person would ever build by hand, narrow enough that neither one
# is a loop over a body an agent posted. A table past either is left as text.
_MAX_TABLE_COLS = 32
_MAX_TABLE_ROWS = 200


def _split_row(raw: str) -> list[str]:
    r"""One table row into its cells.

    Leading and trailing pipes are optional -- both styles are in the wild --
    and a pipe escaped as ``\|`` is a pipe IN a cell rather than a boundary,
    which is the only way to write one at all.
    """
    text = raw.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    cells, current, i = [], [], 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text) and text[i + 1] == "|":
            current.append("|")          # the backslash is consumed, as everywhere
            i += 2
            continue
        if ch == "|":
            cells.append("".join(current).strip())
            current = []
            i += 1
            continue
        current.append(ch)
        i += 1
    cells.append("".join(current).strip())
    return cells


def _is_table_row(raw: str) -> bool:
    """A row has an unescaped pipe in it. Cheap, and the delimiter row is what
    actually decides whether any of this is a table."""
    return bool(re.search(r"(?<!\\)\|", raw))


def _alignments(raw: str, columns: int) -> list[str] | None:
    """The alignment of each column, or None if this is not a delimiter row."""
    cells = _split_row(raw)
    if len(cells) != columns:
        return None
    out = []
    for cell in cells:
        if not _DELIM_CELL.match(cell):
            return None
        cell = cell.strip()
        if cell.startswith(":") and cell.endswith(":"):
            out.append("center")
        elif cell.endswith(":"):
            out.append("right")
        elif cell.startswith(":"):
            # Left is what a cell does anyway, so this changes nothing on
            # screen -- but it is RECORDED, because the serializer reads the
            # class back and a distinction the DOM does not hold is one that
            # autosave quietly rewrites out of the note. ":---" is what was
            # typed; ":---" is what stays there.
            out.append("left")
        else:
            out.append("")
    return out


def _table_html(
    header: list[str], aligns: list[str], rows: list[list[str]], *, tag_base: str
) -> str:
    """The one shape a table has in this app. notes_serialize.js walks exactly
    this back into markdown, so it is a contract rather than a rendering
    choice -- change one and the other stops round-tripping."""

    def cell(tag: str, text: str, align: str) -> str:
        # A CLASS, never an inline style. The editable DOM is a closed
        # vocabulary the serializer reads back, and a style attribute is a
        # thing it would have to parse rather than recognise.
        css = f' class="ta-{align}"' if align else ""
        return f"<{tag}{css}>{_inline(text, tag_base=tag_base)}</{tag}>"

    width = len(header)
    out = ['<table class="note-table"><thead><tr>']
    out += [cell("th", text, aligns[i]) for i, text in enumerate(header)]
    out.append("</tr></thead><tbody>")
    for row in rows:
        # Pad short rows and drop long ones rather than raising: a half-typed
        # table is the normal state of a table being typed.
        padded = (row + [""] * width)[:width]
        out.append("<tr>")
        out += [cell("td", text, aligns[i]) for i, text in enumerate(padded)]
        out.append("</tr>")
    out.append("</tbody></table>")
    return "".join(out)


_HARD_MARK = "\x1f"   # whitespace-class, so a URL or emphasis run stops at it


def _is_hard(line: str) -> bool:
    """True when `line` ends in an ODD number of backslashes: a CommonMark hard
    break. An even count is escaped backslashes (the serializer writes a literal
    backslash as two), so a line ending in two backslashes is text, not a break."""
    stripped = line.rstrip()
    return (len(stripped) - len(stripped.rstrip("\\"))) % 2 == 1


def _join_lines(lines: list[str]) -> str:
    """Join the lines of one paragraph / list item. A line ending in a hard-break
    backslash is joined to the next with _HARD_MARK (the backslash dropped), any
    other with a space as before. The mark becomes <br> after _inline has run,
    so emphasis or a link can span the break. The last line keeps its backslash:
    nothing follows it to break onto."""
    out = ""
    for i, line in enumerate(lines):
        last = i == len(lines) - 1
        hard = not last and _is_hard(line)
        text = line.rstrip()[:-1] if hard else line
        out += text
        if not last:
            out += _HARD_MARK if hard else " "
    return out


def render(body: str | None, *, tag_base: str = "/notes", link_cards: bool = False) -> str:
    """Markdown -> HTML. Never returns anything it did not build itself.

    `tag_base` is the page an inline #tag filters. The same renderer serves
    Notes and Posts, and a tag written in a post has to filter the FEED --
    sending it to the notes wall lands on a tag that probably has no notes,
    which reads as a broken link rather than as a filter.

    `link_cards` turns a URL alone on its own line into a preview card that
    fetches itself. OFF by default, and deliberately off for the EDITOR: the
    editable DOM is a closed vocabulary that the serializer walks back into
    markdown, and a card is markup no markdown describes. Tiles are read-only,
    so that is where cards are allowed to exist. See templating.note_markdown.
    """
    if not body:
        return ""

    # Tasks are numbered in source order so a checkbox in the rendered note can
    # say which line it came from. Position, not text: two identical to-dos are
    # a normal thing to write, and only the index tells them apart. Shared
    # across every level of quote nesting (via `nonlocal` in `_blocks`, which
    # closes over this one variable no matter how deep the recursion goes) --
    # a task inside a quote is still a task somebody can tick, and it needs a
    # number that does not collide with one outside it.
    task_index = 0

    def _blocks(lines: list[str]) -> str:
        """Render one run of block-level lines. Called once for the whole
        body, and recursively for the lines inside a blockquote -- see the
        _QUOTE branch below. Every closure in here (out, list_stack, para, ...)
        is fresh per call, which is exactly what recursing into a quote needs:
        its contents are their own block scope, not a continuation of the
        scope around it.
        """
        nonlocal task_index
        out: list[str] = []
        # (tag, indent) pairs, so a nested list closes at the right depth.
        list_stack: list[str] = []
        indents: list[int] = []
        # Parallel to list_stack: whether closing that level also has to close the
        # <li> it was opened inside. See open_list.
        owes_li: list[bool] = []
        para: list[str] = []
        in_code = False
        code_lang = ""
        code_buf: list[str] = []

        def flush_para() -> None:
            if not para:
                return
            text = _join_lines(para)
            if link_cards and len(para) == 1 and _is_lone_url(text):
                # The link itself is the fallback content, so the card degrades to
                # exactly what it replaced: without htmx, or before the fetch lands,
                # or when the site refuses us, what is on screen is the working link.
                url = html.escape(text, quote=True)
                # hx-target="this" is NOT optional and not a default being restated.
                # htmx attributes are inherited, and this card sits inside a note
                # tile whose <article> carries hx-target="#notes-wall" -- so without
                # its own target the card loaded itself over the entire wall and
                # took every other note on the page with it.
                #
                # data-link-url and contenteditable=false are what let this exist
                # inside the EDITOR as well as on a tile. Together they make the
                # card one atomic object: the caret cannot get inside it, backspace
                # takes the whole thing, and notes_serialize.js reads the attribute
                # to write the bare URL back out. That is the closed vocabulary
                # being extended on both sides at once, which is the only way a new
                # element is allowed into the editable DOM.
                out.append(
                    f'<div class="link-card is-loading" data-link-url="{url}"'
                    f' contenteditable="false"'
                    f' hx-get="/ui/link-preview?u={urlquote(text, safe="")}"'
                    f' hx-trigger="load" hx-target="this" hx-swap="outerHTML">'
                    f'<a href="{url}" target="_blank" rel="noopener noreferrer">{url}</a>'
                    f"</div>"
                )
                para.clear()
                return
            out.append(f"<p>{_inline(text, tag_base=tag_base).replace(_HARD_MARK, '<br>')}</p>")
            para.clear()

        # The most recent <li>, kept editable so a hard-break continuation line
        # can extend it. Valid only while it is still out[-1] (see _continues_li).
        last_li: dict = {}

        def li_html(item: dict) -> str:
            text = _join_lines(item["lines"])
            body = _inline(text, tag_base=tag_base).replace(_HARD_MARK, "<br>")
            if item["task"] is None:
                return f"<li>{body}</li>"
            number, checked = item["task"]
            label = html.escape(text.replace(_HARD_MARK, " "), quote=True)
            # Live, not disabled -- see the long note on tasks in the branch below.
            return (
                f'<li class="note-task">'
                f'<input type="checkbox" data-task="{number}" aria-label="{label}"{checked}>'
                f"<span>{body}</span></li>"
            )

        def emit_li(text: str, task: tuple[int, str] | None = None) -> None:
            item = {"lines": [text], "task": task}
            out.append(li_html(item))
            last_li.clear()
            last_li.update(item=item, idx=len(out) - 1)

        def continues_li(raw: str) -> bool:
            """A line right after a list item whose text ended in a hard-break
            backslash belongs to that item, indented or not. Anything that would
            start a block of its own (bullet, heading, quote, rule, fence, table
            row) must be written escaped to continue the item -- exactly what the
            serializer does -- or it ends the item as it always did."""
            if not last_li or last_li["idx"] != len(out) - 1 or in_code:
                return False
            if not _is_hard(last_li["item"]["lines"][-1]):
                return False
            line = raw.strip()
            if not line:
                return False
            if line == "\\" or _ESCAPED_LINE_START.match(line):
                return True
            return not (
                _BULLET.match(line) or _ORDERED.match(line) or _HEADING.match(line)
                or _QUOTE.match(line) or _RULE.match(line) or _FENCE.match(line)
                or _is_table_row(line)
            )

        def close_one() -> None:
            out.append(f"</{list_stack.pop()}>")
            indents.pop()
            if owes_li.pop():
                out.append("</li>")

        def close_lists() -> None:
            while list_stack:
                close_one()

        def close_all() -> None:
            flush_para()
            close_lists()

        def open_list(tag: str, indent: int) -> None:
            """Open, close or switch list levels so `indent` is the current one.

            Indentation is compared, not counted in units of two: people indent
            nested bullets by two spaces, four spaces, or a tab, and any consistent
            choice nests correctly this way.
            """
            while list_stack and indents[-1] > indent:
                close_one()
            if list_stack and indents[-1] == indent:
                if list_stack[-1] == tag:
                    return
                # Switching ul <-> ol at the same depth. Any <li> this level was
                # opened inside encloses the replacement too, so the debt moves
                # across rather than being paid here and immediately re-borrowed.
                carried = owes_li.pop()
                out.append(f"</{list_stack.pop()}>")
                indents.pop()
            else:
                # Going deeper. A nested list is a CHILD of the item it hangs
                # under, not its sibling -- <ul> and <ol> admit no element but
                # <li>, and a sub-list parked next to its parent item is markup no
                # spec describes. So take the closing tag back off the item above
                # and settle it when this level closes.
                carried = bool(list_stack) and bool(out) and out[-1].endswith("</li>")
                if carried:
                    out[-1] = out[-1][: -len("</li>")]
            out.append(f"<{tag}>")
            list_stack.append(tag)
            indents.append(indent)
            owes_li.append(carried)

        # Indexed rather than a plain walk over the lines, because one block needs
        # to see more than the line it is on: a table is only a table if the row
        # after the header is a delimiter. `skip_to` is how a block that consumed
        # several lines tells the loop it has already dealt with them -- chosen
        # over rewriting this as a while loop because every branch below ends in
        # `continue`, and converting those by hand is how you drop an `i += 1`.
        skip_to = 0

        for index, raw in enumerate(lines):
            if index < skip_to:
                continue
            if continues_li(raw):
                line = raw.strip()
                if line != "\\" and _ESCAPED_LINE_START.match(line):
                    line = line[1:]
                last_li["item"]["lines"].append(line)
                out[last_li["idx"]] = li_html(last_li["item"])
                continue
            escaped = _ESCAPED_LINE_START.match(raw)
            if escaped and not in_code:
                # Same "a plain line ends an open list" rule as the fallback case
                # below -- an escaped line is just forced-plain-text, so it has to
                # close a list the same way unescaped plain text would.
                if list_stack:
                    close_lists()
                # The backslash is consumed, never rendered -- it exists purely to
                # tell this parser "don't", and showing it would defeat the point.
                para.append(raw[1:].strip())
                continue

            fence = _FENCE.match(raw)
            if fence:
                if in_code:
                    # data-lang as well as the class: the class is what the
                    # serializer reads back (and has always been), the attribute is
                    # what the stylesheet prints in the corner of the block. Same
                    # escaped value, so a fence language cannot carry markup into
                    # either one.
                    safe_lang = html.escape(code_lang)
                    lang = f' class="lang-{safe_lang}" data-lang="{safe_lang}"' if code_lang else ""
                    out.append(f"<pre{lang}><code>{html.escape(chr(10).join(code_buf))}</code></pre>")
                    code_buf.clear()
                    in_code = False
                else:
                    close_all()
                    in_code = True
                    code_lang = fence.group(1)
                continue
            if in_code:
                code_buf.append(raw)
                continue

            if raw.strip() == "\\" and para and _is_hard(para[-1]):
                # An EMPTY line inside a paragraph that is mid hard-break: the
                # serializer's spelling of two <br> in a row ("a\\", "\\", "b").
                para.append("\\")
                continue

            if raw.strip() == "\\":
                # A blank line the writer put there on purpose. The WYSIWYG editor
                # (notes.js) emits a lone backslash for an empty paragraph, because
                # a literal blank line in the source is already how markdown
                # separates two blocks -- it cannot ALSO mean "and leave a visible
                # gap here", so pressing Enter twice used to serialize away to
                # nothing. Consumed here; the backslash itself is never rendered.
                close_all()
                out.append('<p class="note-blank"><br></p>')
                continue

            if not raw.strip():
                close_all()
                continue

            if _RULE.match(raw):
                close_all()
                out.append("<hr>")
                continue

            # A table, if the line after this one says so. Placed after the fence
            # check -- a row of pipes inside a code block is code -- and before the
            # heading and paragraph handling, which would otherwise swallow it.
            if _is_table_row(raw) and index + 1 < len(lines):
                header = _split_row(raw)
                aligns = _alignments(lines[index + 1], len(header))
                if aligns is not None and len(header) <= _MAX_TABLE_COLS:
                    rows: list[list[str]] = []
                    cursor = index + 2
                    while (
                        cursor < len(lines)
                        and lines[cursor].strip()
                        and _is_table_row(lines[cursor])
                        and len(rows) < _MAX_TABLE_ROWS
                    ):
                        rows.append(_split_row(lines[cursor]))
                        cursor += 1
                    # Only if the body stopped for a reason other than the ceiling.
                    # A table too big for this is left as the text it was, rather
                    # than silently rendering the first 200 rows of it and dropping
                    # the rest where nobody would notice.
                    if len(rows) < _MAX_TABLE_ROWS:
                        close_all()
                        out.append(_table_html(header, aligns, rows, tag_base=tag_base))
                        skip_to = cursor
                        continue

            heading = _HEADING.match(raw)
            if heading:
                close_all()
                level = min(len(heading.group(1)) + 1, 6)   # "# " renders as h2: the
                # note's own title owns h1 on the card, and a body heading must not
                # outrank it.
                out.append(f"<h{level}>{_inline(heading.group(2), tag_base=tag_base)}</h{level}>")
                continue

            quote = _QUOTE.match(raw)
            if quote:
                close_all()
                # A quote is a block CONTAINER, not one blockquote per line --
                # consecutive ">" lines are gathered here into ONE run and fed
                # back through this same block parser, recursively, so a list
                # (nested or not), a heading, a task, a fence, or a plain
                # paragraph inside a quote renders exactly as it would outside
                # one. Before this, each line got its own <blockquote> with
                # nothing but inline text in it, which is how a nested bullet
                # list typed inside a quote (the owner's post #100 on the live
                # feed: "- Sidebar" with two more levels under it, all under a
                # leading "> ") came back as seventeen one-line quotes and no
                # <ul> at all -- every "- " sat there as literal text, because
                # nothing ever asked this parser to look at it as a list.
                #
                # A bare ">" (no text after it, `_QUOTE`'s \s? and (.*) both
                # matching nothing) is a BLANK QUOTED line and keeps the quote
                # open -- it is what a blockquote uses in place of the blank
                # line that would otherwise separate two of its own blocks.
                # Only a line with no ">" at all -- which doesn't match
                # `_QUOTE` and so isn't gathered here -- ends the quote, the
                # same way a genuinely blank line ends a paragraph above.
                inner: list[str] = []
                cursor = index
                while cursor < len(lines):
                    nested_quote = _QUOTE.match(lines[cursor])
                    if not nested_quote:
                        break
                    inner.append(nested_quote.group(1))
                    cursor += 1
                out.append(f"<blockquote>{_blocks(inner)}</blockquote>")
                skip_to = cursor
                continue

            task = _TASK.match(raw)
            if task:
                flush_para()
                open_list("ul", len(task.group(1)))
                checked = " checked" if task.group(2).lower() == "x" else ""
                # Live, not disabled. Ticking it writes the change back into the
                # stored markdown -- see notes.toggle_task -- so the box and the
                # source can't disagree, which is what disabling it was protecting
                # against before there was anywhere to write the answer.
                #
                # aria-label, not a wrapping <label> or aria-labelledby: the span
                # beside it is exactly the DOM shape notes_serialize.js reads back
                # into markdown (see this module's own note on the closed
                # vocabulary it shares with notes.js), so nothing here can change
                # without touching that serializer too -- an attribute on the
                # checkbox itself is the one way to give it a name without
                # reshaping what's already there. The raw (pre-_inline) task text
                # is close enough for a screen reader to announce "second task",
                # not "checkbox" -- it doesn't need to be markdown-clean, just not
                # silent.
                emit_li(task.group(3), (task_index, checked))
                task_index += 1
                continue

            bullet = _BULLET.match(raw)
            if bullet:
                flush_para()
                open_list("ul", len(bullet.group(1)))
                emit_li(bullet.group(2))
                continue

            ordered = _ORDERED.match(raw)
            if ordered:
                flush_para()
                open_list("ol", len(ordered.group(1)))
                emit_li(ordered.group(3))
                continue

            if list_stack:
                # A plain line straight after a list ends the list. Markdown's lazy
                # continuation would fold it into the last item instead, but that
                # needs a paragraph inside an <li> and this renderer emits flat
                # items -- ending the list keeps the output valid HTML and the
                # rendered result matches what the composer previews.
                close_lists()

            para.append(raw.strip())

        if in_code:
            # An unclosed fence still has to render -- a half-typed note is the
            # normal state of a note.
            out.append(f"<pre><code>{html.escape(chr(10).join(code_buf))}</code></pre>")
        close_all()
        return "\n".join(out)

    return _blocks((body or "").replace("\r\n", "\n").split("\n"))


def plain_text(body: str | None, limit: int = 240) -> str:
    """Markdown stripped to readable text, for search snippets and ntfy bodies."""
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", body or "")
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    # Deliberate-blank-line markers are layout, not words -- a search snippet
    # that led with a stray backslash would be reading punctuation aloud.
    text = re.sub(r"(?m)^\\$", "", text)
    # A hard-break backslash at a line end is layout too (the line joins on).
    text = re.sub(r"(?m)(?<!\\)((?:\\\\)*)\\$", r"\1 ", text)
    # Escapes are instructions to the parser, not characters of the note: a
    # snippet that read "2 \* 3" would be quoting punctuation at the reader.
    # Before the strip below, which would otherwise leave the backslash behind.
    text = _ESCAPED_INLINE.sub(r"\1", text)
    # A table's delimiter row is punctuation about the table, not words in it;
    # left in, a snippet of a note that opens with one reads as a row of
    # dashes. The pipes go too, so the cells read as the phrase they are.
    text = re.sub(r"(?m)^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$", "", text)
    text = text.replace("\\|", "|").replace("|", " ")
    # Strip markup only where it IS markup, never a literal `_`/`-` sitting
    # inside a word -- the old blanket `[#*_>`~-]+` -> " " here turned every
    # `@handle`, `#tag`, or hyphenated word in an excerpt into a space, e.g.
    # "@auditor_c" read back as "@auditor c" in the inbox/search snippet.
    text = re.sub(r"(?m)^#{1,6}\s+", "", text)  # heading markers at line start
    text = re.sub(r"(?m)^(?:>\s?)+", "", text)  # blockquote markers at line start
    text = re.sub(r"(?m)^\s*(?:-{3,}|\*{3,}|_{3,})\s*$", "", text)  # --- / *** / ___ rules
    text = re.sub(r"(?m)^\s*[-*+]\s+", "", text)  # a leading list bullet, not a mid-word hyphen
    text = text.replace("`", "")  # inline code / fence markers, wherever they fall
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)  # **bold**
    text = re.sub(r"__(.+?)__", r"\1", text)  # __bold__
    text = re.sub(r"~~(.+?)~~", r"\1", text)  # ~~strike~~
    # Single-marker emphasis only counts as markup when it WRAPS a run of
    # text (flanked by a non-word character or the string edge) -- an
    # intraword `_` like "auditor_c" or a hyphen like "well-known" never
    # matches either lookbehind, so they're left as ordinary characters.
    text = re.sub(r"(?<!\w)\*(?!\s)(.+?)(?<!\s)\*(?!\w)", r"\1", text)
    text = re.sub(r"(?<!\w)_(?!\s)(.+?)(?<!\s)_(?!\w)", r"\1", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]
