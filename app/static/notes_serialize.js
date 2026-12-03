/* The editor's DOM -> markdown serializer, and the only half of the notes
 * editor whose correctness is checkable without a human.
 *
 * It lives in its own file so it can be loaded by node as well as by a browser.
 * markdown -> render() -> serialize() -> render() has to be a fixpoint: opening
 * a note and closing it untouched must not rewrite it, and every construct the
 * renderer emits has to survive the trip back. That invariant used to be
 * guarded by comments and by the owner finding the breakage; it is now guarded by
 * tests/test_phase35_roundtrip.py, which feeds real render() output through
 * this file under node.
 *
 * The contract with app/services/markdown.py is a CLOSED VOCABULARY: the editor
 * DOM only ever holds tags render() emits, and this file only ever emits
 * markdown render() parses. Adding a construct means adding it on both sides.
 *
 * Nothing here may touch `document`, `window`, the selection, or execCommand --
 * it runs under a ~60-line DOM shim in the tests. The node surface it is
 * allowed to use is exactly: nodeType, tagName, childNodes, textContent,
 * getAttribute, and `checked` on an input. No cloneNode, no querySelector, no
 * classList: those cost the shim more than doing the walk by hand costs here.
 */

(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.lifedashSerialize = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  // Only text render() would ACTUALLY re-read as a block gets escaped. Testing
  // the first character alone turned "**bold**" into "\**bold**" -- harmless
  // once rendered, but it polluted the markdown an agent reads over the API.
  // Kept in step with markdown.py's own block patterns.
  var BLOCK_TRIGGER =
    /^(?:#{1,6}\s|[-*+]\s|\d+[.)]\s|>|```|(?:-{3,}|\*{3,}|_{3,})\s*$)/;

  // A line that is exactly one backslash means "an empty line the person typed
  // on purpose". A literal blank line in the source can't carry that meaning --
  // markdown already spends it separating one block from the next, so pressing
  // Enter twice and pressing it three times would store identically and every
  // deliberate gap got eaten on save. markdown.py consumes this and never
  // renders the backslash; other markdown renderers show nothing for it either.
  var BLANK_LINE = "\\";
  var BLANKABLE = /^(?:P|DIV|H[1-6]|BLOCKQUOTE)$/;

  // What may never appear in the middle of a line of markdown without meaning
  // something. A block that carries one of these is not a run of inline text
  // and cannot be glued to its neighbour -- see serializeBlock.
  var BLOCK_TAGS = /^(?:P|DIV|H[1-6]|BLOCKQUOTE|PRE|HR|UL|OL|TABLE)$/;

  // Characters that would be READ BACK as formatting if they were stored bare.
  // Typing "2 * 3" or "a [note] here" has to survive the save, and the only way
  // to say "this asterisk is an asterisk" in markdown is to escape it.
  // markdown.py::_inline decodes exactly these on the way back out.
  var INLINE_ESCAPE = /([\\`*~[])/g;

  // A <br> inside a run of inline text is a soft line break, and what it
  // becomes depends on who is asking: a paragraph or list item writes a
  // CommonMark hard break (a backslash, then a newline -- markdown.py joins
  // those lines with <br>), a heading or table cell has only one line to put
  // it on and writes a space. inlineNode cannot know which, so it leaves this
  // marker and each block-level caller settles it with hardBreaks/softBreaks.
  // U+0001 never appears in real text: escapeText strips it.
  //
  // A literal backslash in the text is escaped to two by INLINE_ESCAPE, so a
  // text node ending in a backslash followed by a <br> comes out as three, an
  // odd count, which markdown.py reads as a break after an escaped backslash.
  var BREAK = "\u0001";
  var BREAK_RE = /\u0001/g;

  function isElement(node) {
    return node && node.nodeType === 1;
  }

  function eachChild(node, fn) {
    var kids = node.childNodes;
    for (var i = 0; i < kids.length; i++) fn(kids[i], i);
  }

  function attr(node, name) {
    return (node.getAttribute && node.getAttribute(name)) || "";
  }

  function hasClass(node, name) {
    return (" " + attr(node, "class") + " ").indexOf(" " + name + " ") !== -1;
  }

  function isCheckbox(node) {
    return isElement(node) && node.tagName === "INPUT"
      && attr(node, "type").toLowerCase() === "checkbox";
  }

  function isList(node) {
    return isElement(node) && (node.tagName === "UL" || node.tagName === "OL");
  }

  // The first <code> at any depth, which is where render() puts a fence's text.
  function findCode(node) {
    var found = null;
    eachChild(node, function (child) {
      if (found || !isElement(child)) return;
      if (child.tagName === "CODE") found = child;
      else found = findCode(child);
    });
    return found;
  }

  function isBlock(node) {
    return isElement(node) && BLOCK_TAGS.test(node.tagName);
  }

  function escapeLead(text) {
    return BLOCK_TRIGGER.test(text) ? "\\" + text : text;
  }

  function escapeText(text) {
    // A non-breaking space is the browser's, not the writer's. contenteditable
    // emits one for a space at the end of a run -- so every space that ended a
    // word, and every space typed after a URL, arrived in the stored markdown
    // as U+00A0. It LOOKS like a space, which is what made it worth catching:
    // the note reads correctly while its source quietly holds a character that
    // is not a space to anything matching on one, this file's own patterns
    // included. Code blocks keep theirs -- see preText, which does not come
    // through here.
    //
    // Written as escapes rather than as the characters themselves: a literal
    // U+00A0 in this source is invisible to whoever reads it next, and one
    // reformat away from silently becoming an ordinary space.
    // U+200B is the editor's own scaffolding, never the writer's: it is the
    // one real character a caret can stand on just outside an <s> it has been
    // walked out of (see stepOutOfInline in notes.js). It has no business in
    // the markdown that gets stored.
    return text
      .replace(/\u00a0/g, "\u0020")
      .replace(/\u200b/g, "")
      .replace(BREAK_RE, "")
      .replace(INLINE_ESCAPE, "\\$1");
  }

  // The text of a <pre>, newlines and all. textContent looked equivalent and
  // wasn't: pressing Enter inside a code block leaves <div>s and <br>s behind,
  // and textContent concatenates their text with nothing in between -- a
  // twenty-line script came back as one very long line.
  function preText(node) {
    var out = "";
    eachChild(node, function (child) {
      if (child.nodeType === 3) { out += child.textContent; return; }
      if (!isElement(child)) return;
      // The language picker sits inside the <pre>; its option labels are not
      // lines of anybody's code.
      if (isChrome(child)) return;
      if (child.tagName === "BR") { out += "\n"; return; }
      if (isBlock(child) && out && out.slice(-1) !== "\n") out += "\n";
      out += preText(child);
    });
    return out;
  }

  // --------------------------------------------------------------- inline

  // Editor furniture -- the language picker on a code block, and whatever
  // joins it later. It lives in the editable DOM because that is where the
  // person is looking, but it is the EDITOR's, not the note's: nothing it
  // contains may ever reach the markdown.
  function isChrome(node) {
    return isElement(node) && !!attr(node, "data-editor-chrome");
  }

  function inlineNode(child) {
    if (child.nodeType === 3) return escapeText(child.textContent);
    if (!isElement(child)) return "";
    if (isChrome(child)) return "";
    // A preview card that has ended up inline -- the browser can park one
    // inside a paragraph when a line is joined. Same answer as at block level.
    var linked = attr(child, "data-link-url");
    if (linked) return linked;
    var tag = child.tagName;
    if (tag === "BR") return BREAK;
    if (tag === "STRONG" || tag === "B") return "**" + serializeInline(child) + "**";
    if (tag === "EM" || tag === "I") return "*" + serializeInline(child) + "*";
    if (tag === "DEL" || tag === "S" || tag === "STRIKE") return "~~" + serializeInline(child) + "~~";
    if (tag === "CODE") return "`" + child.textContent + "`";
    if (tag === "A") {
      // A tag anchor is just the #tag text -- render() rebuilds the link.
      // This branch also catches a note-ref (#47, class "note-inline-tag
      // note-ref" -- see markdown.py::_NOTE_REF): its whole textContent is
      // "#47" too, so it round-trips for free through the exact same check,
      // with nothing added here.
      if (hasClass(child, "note-inline-tag")) return child.textContent;
      // The href may have been typed by hand. It is NOT validated here on
      // purpose: markdown.py scheme-checks every URL on the way back out, so
      // a javascript: link stored in the source renders as plain text rather
      // than as a link, and one honest check beats two half-checks.
      var href = attr(child, "href");
      var label = serializeInline(child);
      // Slice 15D: two shapes a link edit can leave behind that markdown
      // has no honest spelling for. An anchor whose text has all been
      // backspaced away is "[](url)" -- a link with nothing to click, which
      // render() would then rebuild as an invisible anchor forever -- so it
      // is dropped: the person deleted every letter of it, and the letters
      // were the link. An anchor with no href at all (a <a name> the
      // browser kept, say) is its text and nothing more. (escapeText has
      // already stripped the editor's own zero-width scaffolding from the
      // label, so a "blank" one here is genuinely blank.)
      if (!label.trim()) return label;
      if (!href) return label;
      // A URL somebody just typed into the note. render() autolinks it, and
      // writing it back as [url](url) would permanently rewrite the source on
      // the first open of a note nobody edited.
      if (!attr(child, "title") && label === href && !hasClass(child, "note-attachment")) {
        return href;
      }
      return "[" + label + "](" + href + titlePart(child) + ")";
    }
    if (tag === "IMG") {
      return "![" + attr(child, "alt") + "](" + attr(child, "src") + titlePart(child) + ")";
    }
    // A block that has ended up inline -- a <p> inside an <li>, an <hr> the
    // browser parked mid-paragraph. Its text is not a continuation of the text
    // beside it, and running them together is how "> a" and "> b" became "ab".
    if (isBlock(child)) return " " + serializeInline(child) + " ";
    // Anything else -- a stray <span>, a <u> the browser's own Ctrl+U made, the
    // text half of a task <li> -- is a wrapper, and its children are what
    // matter. The formatting such a wrapper carries has no markdown to go to.
    return serializeInline(child);
  }

  function titlePart(node) {
    var title = attr(node, "title");
    return title ? ' "' + title + '"' : "";
  }

  function serializeInlineNodes(nodes) {
    var out = "";
    for (var i = 0; i < nodes.length; i++) out += inlineNode(nodes[i]);
    return out;
  }

  function serializeInline(node) {
    return serializeInlineNodes(node.childNodes);
  }

  // Leading and trailing breaks are the browser's (the placeholder <br> that
  // keeps an empty line open, the one Shift+Enter leaves at the end), not the
  // writer's, so they go the way surrounding whitespace does.
  function trimBreaks(text) {
    return text.replace(/^[\s\u0001]+|[\s\u0001]+$/g, "");
  }

  // The lines of one inline run, each already escaped against reading as a
  // block of its own (a line after a break can start with "- " or "# ").
  function breakLines(text) {
    return trimBreaks(text).split(BREAK).map(escapeLead);
  }

  // Paragraph text: lines joined by a backslash and a newline. An empty line
  // between two breaks is just the backslash, which markdown.py reads as an
  // empty line INSIDE the paragraph because the line before it is mid-break.
  function hardBreaks(text) {
    return breakLines(text).join("\\\n");
  }

  // Heading / table cell: one line, so a break is a space.
  function softBreaks(text) {
    return trimBreaks(text).replace(BREAK_RE, " ");
  }

  // ---------------------------------------------------------------- lists

  // An <li>'s children fall into three buckets, and every one of them is
  // load-bearing: the checkbox that makes it a task, the sub-list that hangs
  // under it, and the inline content that is the item itself.
  var CHECKBOX_WRAPPER = /^(?:SPAN|LABEL|P|DIV)$/;

  function isBlankText(node) {
    return node.nodeType === 3 && !node.textContent.trim();
  }

  // A checkbox the browser wrapped (span/label/p) as the first thing in an
  // item is still the item's checkbox. Returns the checkbox and the wrapper's
  // other children, so the item text does not lose them, or null.
  function peelCheckbox(node) {
    var kids = [];
    eachChild(node, function (child) { kids.push(child); });
    for (var i = 0; i < kids.length; i++) {
      if (isBlankText(kids[i])) continue;
      if (isCheckbox(kids[i])) {
        return { checkbox: kids[i], rest: kids.slice(i + 1) };
      }
      if (isElement(kids[i]) && CHECKBOX_WRAPPER.test(kids[i].tagName)) {
        var inner = peelCheckbox(kids[i]);
        if (inner) {
          return { checkbox: inner.checkbox, rest: inner.rest.concat(kids.slice(i + 1)) };
        }
      }
      return null;
    }
    return null;
  }

  function splitItem(li) {
    var parts = { checkbox: null, nested: [], inline: [] };
    var kids = [];
    eachChild(li, function (child) { kids.push(child); });
    // Only the FIRST meaningful child can be a (wrapped) checkbox.
    for (var i = 0; i < kids.length; i++) {
      if (isBlankText(kids[i])) continue;
      if (isElement(kids[i]) && CHECKBOX_WRAPPER.test(kids[i].tagName)) {
        var peeled = peelCheckbox(kids[i]);
        if (peeled) {
          parts.checkbox = peeled.checkbox;
          kids = kids.slice(0, i).concat(peeled.rest, kids.slice(i + 1));
        }
      }
      break;
    }
    kids.forEach(function (child) {
      if (isList(child)) parts.nested.push(child);
      else if (!parts.checkbox && isCheckbox(child)) parts.checkbox = child;
      else parts.inline.push(child);
    });
    return parts;
  }

  // An item's own text. A <li> can hold whole blocks -- Chrome puts a <p> in
  // there after Enter, and a pasted item can arrive with two -- and this
  // renderer emits flat items, so the blocks become one line separated by
  // spaces rather than running together into one word.
  function serializeItemText(nodes) {
    var pieces = [];
    var run = [];
    function flushRun() {
      var text = trimBreaks(serializeInlineNodes(run));
      if (text) pieces.push(text);
      run = [];
    }
    nodes.forEach(function (child) {
      if (isBlock(child)) {
        flushRun();
        var text = trimBreaks(serializeInline(child));
        if (text) pieces.push(text);
      } else {
        run.push(child);
      }
    });
    flushRun();
    return pieces.join(" ");
  }

  function serializeList(list, indent) {
    var lines = [];
    var ordered = list.tagName === "OL";
    var number = 0;

    // One item, from anything with childNodes. A real <li> is passed as is; a
    // run of text/inline nodes the browser left directly under the <ul> (a
    // select-all + Delete does it) comes through as a stand-in.
    function emitItem(li) {
      var parts = splitItem(li);
      var text = serializeItemText(parts.inline);
      var nested = parts.nested.map(function (sub) {
        return serializeList(sub, indent + 1);
      }).filter(Boolean);

      // An item with no text and nothing under it is the empty row left behind
      // by pressing Enter to get out of a list. Storing it grew every checklist
      // a phantom "- [ ]" per exit, and an empty line inside a list is also
      // what makes render() close the list early.
      if (!text && !nested.length) return;

      number += 1;
      var pad = new Array(indent + 1).join("  ");
      var marker = parts.checkbox
        ? "- [" + (parts.checkbox.checked ? "x" : " ") + "] "
        : (ordered ? number + ". " : "- ");

      // A <br> inside the item is a hard break: the line ends in a backslash
      // and the next one is indented under the item, which is how markdown.py
      // knows it continues this item rather than ending the list.
      var textLines = breakLines(text);
      textLines.forEach(function (line, i) {
        var body = line + (i === textLines.length - 1 ? "" : "\\");
        lines.push(i === 0 ? pad + marker + body : pad + "  " + body);
      });
      nested.forEach(function (sub) { lines.push(sub); });
    }

    var strays = [];
    function flushStrays() {
      if (strays.length) emitItem({ childNodes: strays });
      strays = [];
    }

    eachChild(list, function (child) {
      // Text and inline elements directly inside the list are an item of their
      // own, not nothing: dropping them deleted whatever was typed there.
      if (child.nodeType === 3 ||
          (isElement(child) && !isBlock(child) && !isList(child) && child.tagName !== "LI")) {
        strays.push(child);
        return;
      }
      flushStrays();
      if (!isElement(child)) return;
      // Two shapes of nesting have to survive. render() nests a sub-list INSIDE
      // the <li> it hangs under; execCommand has been seen to leave it as a
      // SIBLING. Missing the second one meant opening a note with an indented
      // list and letting autosave fire silently deleted every indented item.
      //
      // A sibling sublist whose own items are all still empty (Enter then Tab,
      // before anything is typed into the new subbullet) serializes to "" --
      // emitItem already drops that case via .filter(Boolean) on its own
      // nested[], and this one has to make the same call, or an empty string
      // lands in `lines` and turns into a spurious blank line once this joins
      // on "\n". That blank line was never visible in the DOM and never meant
      // by anyone, but it made this device's own just-serialized markdown
      // differ from what collab.py's merge3 settles on, which collab.js's
      // applyRemoteBody read as "the server changed something" and answered
      // by replacing the whole block -- evicting the still-empty, still-focused
      // <li> the blank line came from.
      if (isList(child)) {
        var subLines = serializeList(child, indent + 1);
        if (subLines) lines.push(subLines);
        return;
      }
      if (child.tagName !== "LI") return;
      emitItem(child);
    });
    flushStrays();
    return lines.join("\n");
  }

  // --------------------------------------------------------------- blocks

  // Every line of a blockquote's own serialized content, quoted -- including
  // the blank lines a block separator ("\n\n") leaves between two blocks
  // inside it, which become a BARE ">" rather than "" so the quote stays open
  // instead of ending right there. Mirrors markdown.py's own read of this: a
  // line with no ">" at all is what ends a quote, and a bare ">" is a quoted
  // blank line, not an unquoted one.
  function quotePrefixAll(text) {
    return text.split("\n").map(function (line) {
      return line ? "> " + line : ">";
    }).join("\n");
  }

  function serializeBlockBody(node, kids) {
    var tag = node.tagName;
    if (tag === "P" || tag === "DIV") return hardBreaks(serializeInlineNodes(kids));
    if (/^H[1-6]$/.test(tag)) {
      // render() reserves h1 for the tile's own title, so a body "# " becomes
      // h2. Mirrored here, or a heading would climb a level on every edit.
      var level = Math.min(Math.max(parseInt(tag[1], 10) - 1, 1), 6);
      var heading = softBreaks(serializeInlineNodes(kids));
      return heading ? new Array(level + 1).join("#") + " " + heading : "";
    }
    if (tag === "HR") return "---";
    if (tag === "PRE") {
      var code = findCode(node);
      // render() stores the fence's language in a lang-* class. Carry it back
      // out, or autosaving a note would quietly strip ```python down to ```.
      var lang = (attr(node, "class").match(/lang-([\w-]+)/) || [])[1] || "";
      return "```" + lang + "\n" + preText(code || node) + "\n```";
    }
    // Serialize the element ITSELF rather than only its children. Typing into
    // an empty editor produces a bare <b>text</b> at the root with no <p>
    // around it, and walking just the children would drop the bold on the floor.
    return hardBreaks(inlineNode(node));
  }

  // ---------------------------------------------------------------- tables
  //
  // The exact inverse of markdown._table_html. That pairing is a contract, not
  // a rendering choice: the editor holds only what render() emits, and every
  // pause in typing walks this DOM back into the markdown that gets stored. If
  // one side learns a shape the other does not, an edit silently rewrites the
  // note into something else.

  function cellText(cell) {
    // A pipe inside a cell has to leave as \| or it would split the cell in
    // two on the way back in. Newlines collapse: a table row is one line of
    // markdown, and nothing in a cell can survive being one.
    return softBreaks(serializeInline(cell))
      .replace(/\r?\n/g, " ")
      .replace(/\|/g, "\\|")
      .trim();
  }

  function alignOf(cell) {
    var css = attr(cell, "class");
    if (/\bta-center\b/.test(css)) return ":---:";
    if (/\bta-right\b/.test(css)) return "---:";
    // Explicit left. Renders the same as no marker at all, which is exactly
    // why it has to be carried: a difference the DOM did not record was a
    // difference autosave silently deleted from what somebody wrote.
    if (/\bta-left\b/.test(css)) return ":---";
    return "---";
  }

  function serializeTable(table) {
    var rows = [];
    // querySelectorAll rather than walking tbody: a browser edit can leave a
    // <tr> parked directly under the <table>, and a row that exists on screen
    // has to exist in the markdown.
    eachChild(table, function (part) {
      if (!isElement(part)) return;
      if (part.tagName === "TR") { rows.push(part); return; }
      if (part.tagName === "THEAD" || part.tagName === "TBODY" || part.tagName === "TFOOT") {
        eachChild(part, function (row) {
          if (isElement(row) && row.tagName === "TR") rows.push(row);
        });
      }
    });
    if (!rows.length) return "";

    function cellsOf(row) {
      var out = [];
      eachChild(row, function (cell) {
        if (isElement(cell) && (cell.tagName === "TD" || cell.tagName === "TH")) out.push(cell);
      });
      return out;
    }

    var headCells = cellsOf(rows[0]);
    if (!headCells.length) return "";
    var width = headCells.length;

    var lines = ["| " + headCells.map(cellText).join(" | ") + " |"];
    lines.push("| " + headCells.map(alignOf).join(" | ") + " |");

    for (var i = 1; i < rows.length; i++) {
      var cells = cellsOf(rows[i]).map(cellText);
      // Pad to the header's width. A short row would otherwise come back as a
      // table with a different shape than the one on screen.
      while (cells.length < width) cells.push("");
      lines.push("| " + cells.slice(0, width).join(" | ") + " |");
    }
    return lines.join("\n");
  }

  function serializeBlock(node) {
    if (node.nodeType === 3) {
      var text = node.textContent.trim();
      return text ? escapeLead(text) : "";
    }
    if (!isElement(node)) return "";

    // A link preview card, in any of its shapes: the placeholder the renderer
    // leaves, the loaded card, or the plain-link form somebody chose from the
    // right-click menu. All three carry the URL they were built from, and all
    // three go back to markdown as exactly that -- one line, one URL, which is
    // what was typed in the first place. Without this the card's own title and
    // description would be serialized INTO the note as if the writer had
    // written them.
    var linked = attr(node, "data-link-url");
    if (linked) return linked;

    var tag = node.tagName;
    if (tag === "BR") return "";
    if (isList(node)) return serializeList(node, 0);
    // Before the block-flattening below, which would otherwise take the rows
    // apart and serialize each one as its own paragraph.
    if (tag === "TABLE") return serializeTable(node);

    // A quote is a block CONTAINER, not a single line -- its children are
    // serialized the same way the editor root's own children are (recursing
    // through this same function via serializeBlocks), and the result is
    // quoted line by line, blank lines between blocks included. This is what
    // lets a list -- nested or not -- round-trip out of a quote: render()
    // parses a quote's contents with the SAME block parser it uses everywhere
    // else, so what comes back has to be built the same way. render() used to
    // make one blockquote per markdown line, and the flatten-into-siblings
    // branch below existed to cope with the shapes that left behind
    // (`<blockquote><p>a</p><p>b</p></blockquote>` serializing each <p> as
    // its own "> " line joined by a blank line); a quote is a container now,
    // so it is handled here instead, before that branch ever sees it.
    if (tag === "BLOCKQUOTE") {
      var quotedInner = serializeBlocks(node);
      return quotedInner ? quotePrefixAll(quotedInner) : "";
    }

    // Chrome nests a <ul> INSIDE the <h3> when you click "bullet" with the
    // caret on a heading. That's invalid HTML, and serializing the outer
    // block alone threw the inner one away -- so a block carrying block
    // children (anything left after BLOCKQUOTE's own container handling
    // above) is flattened into siblings rather than swallowing them.
    if (tag !== "PRE") {
      var nested = [];
      var rest = [];
      eachChild(node, function (child) {
        (isBlock(child) ? nested : rest).push(child);
      });
      if (nested.length) {
        var parts = [];
        var lead = serializeBlockBody(node, rest);
        if (lead) parts.push(lead);
        nested.forEach(function (inner) {
          var text = serializeBlock(inner);
          if (text) parts.push(text);
        });
        return parts.join("\n\n");
      }
    }

    return serializeBlockBody(node, node.childNodes);
  }

  // An empty <p> is a blank line somebody pressed Enter for. An empty anything
  // else -- a stray <br> the browser parked at the root, a text node of
  // whitespace -- is punctuation of the DOM rather than of the note, and gets
  // dropped the way it always was.
  function isBlankLine(node) {
    return isElement(node) && BLANKABLE.test(node.tagName);
  }

  // Walks `root`'s own children into the markdown block-list shape: run of
  // inline content and preview cards become one line each, everything else
  // goes through serializeBlock, and a block that came back empty (an empty
  // <p>, say) becomes a deliberate blank line marker rather than vanishing.
  // Shared by the editor root (serialize, below) and a BLOCKQUOTE's own
  // contents (serializeBlock, above) -- a quote's children are a block list
  // exactly the same shape the document's own top level is, just one that
  // gets quoted afterwards rather than stored bare.
  function serializeBlocks(root) {
    var blocks = [];
    var run = [];

    // Inline content sitting straight in the editor root, with no paragraph
    // around it, is ONE line -- not one block per node. Typing into an empty
    // composer produces exactly that, and it got much more common once a typed
    // URL started becoming an <a> as you write: "see https://x" was a text node
    // followed by an anchor, and serializing each root child separately turned
    // one sentence into two blocks with a blank line between them.
    function flushRun() {
      if (!run.length) return;
      var text = hardBreaks(serializeInlineNodes(run));
      if (text) blocks.push(text);
      run = [];
    }

    eachChild(root, function (node) {
      // A preview card is its own block wherever it sits.
      if (isElement(node) && attr(node, "data-link-url")) {
        flushRun();
        blocks.push(attr(node, "data-link-url"));
        return;
      }
      if (node.nodeType === 3 || (isElement(node) && !isBlock(node))) {
        run.push(node);
        return;
      }
      flushRun();
      var text = serializeBlock(node);
      if (text) blocks.push(text);
      else if (isBlankLine(node)) blocks.push(BLANK_LINE);
    });
    flushRun();
    // Trailing blanks are the browser's, not the writer's: contenteditable
    // leaves an empty paragraph parked after the last thing you typed, and
    // storing it would grow the note by one blank line every time it was
    // opened. Blank lines BETWEEN blocks are the ones that were meant. A note
    // that genuinely ends in a gap loses it -- accepted, because no reader can
    // see a trailing blank line and every reader would see the accretion.
    // Applies equally inside a quote: the browser parks an empty <p> at the
    // end of a blockquote the same way it does at the end of the document.
    while (blocks.length && blocks[blocks.length - 1] === BLANK_LINE) blocks.pop();
    return blocks.join("\n\n");
  }

  function serialize(root) {
    // Backstop: no break marker may ever reach the stored markdown.
    return serializeBlocks(root).replace(BREAK_RE, " ");
  }

  return {
    serialize: serialize,
    BLOCK_TRIGGER: BLOCK_TRIGGER,
    BLANK_LINE: BLANK_LINE,
  };
});
