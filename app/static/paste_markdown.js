// Clipboard HTML -> MARKDOWN. Never DOM.
//
// The paste handler used to throw pasted HTML away and keep the plain text,
// with a good reason attached: this editor's whole safety argument is that the
// DOM holds only tags render() emits, and an HTML sanitiser would be a second,
// weaker gatekeeper for markup nobody asked to keep. That argument is still
// right, so this does not sanitise anything.
//
// Instead it READS the pasted HTML and WRITES markdown. What comes out goes to
// /ui/notes/render and comes back as the editor's own vocabulary -- so a
// paste from Word is subject to exactly the escaping, the URL checks and the
// closed tag set that a note written by an agent over the API is. Nothing from
// the clipboard ever becomes an element directly.
//
// An allowlist, and a narrow one. Word's HTML is a swamp of <o:p>, mso-* styles
// and font tags nested six deep, and the only sane reading of it is "what are
// the words, and which of eight shapes is this". Anything not named here
// contributes its text and nothing else.
(function () {
  "use strict";

  // Word documents nest absurdly. Both caps are a hung tab rather than a
  // security boundary -- the boundary is that this produces text.
  var MAX_DEPTH = 50;
  var MAX_NODES = 5000;

  // Must stay in step with markdown._safe_url. Two lists that disagree means
  // the client offers a link the server then refuses, which reads as the paste
  // eating it.
  var SAFE_SCHEME = /^(?:https?:|mailto:)/i;

  // What would be READ BACK as formatting if it were stored bare. The renderer
  // consumes a leading backslash as "don't", which is how a pasted asterisk
  // stays an asterisk.
  function escapeText(text) {
    return String(text).replace(/([\\`*_[\]|~])/g, "\\$1");
  }

  // A <br> inside a paragraph is a hard line break. inline() leaves this
  // marker and whoever owns the finished line settles it: paragraphs and list
  // items write the CommonMark spelling markdown.py reads back as <br> (a
  // backslash, then a newline), headings and table cells have one line only
  // and take a space. Leading/trailing breaks (Word ends many paragraphs with
  // one) are dropped like the whitespace they are.
  var BREAK = "\u0001";
  function trimBreaks(text) {
    return text.replace(/^[\s\u0001]+|[\s\u0001]+$/g, "");
  }
  function hardBreaks(text, pad) {
    return trimBreaks(text).split(BREAK).join("\\\n" + (pad || ""));
  }
  function softBreaks(text) {
    return trimBreaks(text).split(BREAK).join(" ");
  }

  function isSafeHref(href) {
    var value = String(href || "").trim();
    if (!value) return false;
    // Relative links are somebody else's site's paths, and pasting one into a
    // note makes a link to THIS app that goes nowhere. Absolute or not at all.
    return SAFE_SCHEME.test(value);
  }

  function htmlToMarkdown(html) {
    if (!html) return "";

    var doc;
    try {
      // DOMParser, never innerHTML on a live node: assigning to innerHTML runs
      // <img onerror> before there is any chance to look at what arrived.
      doc = new DOMParser().parseFromString(html, "text/html");
    } catch (err) {
      return "";
    }
    if (!doc || !doc.body) return "";

    var budget = MAX_NODES;

    function inline(node, depth) {
      if (depth > MAX_DEPTH || budget-- <= 0) return "";
      if (node.nodeType === 3) return escapeText(node.nodeValue.replace(/\s+/g, " "));
      if (node.nodeType !== 1) return "";

      var tag = node.tagName;
      var kids = children(node, depth + 1);

      if (tag === "BR") return BREAK;
      if (tag === "IMG") {
        // Dropped. Its alt text survives when the image sits INSIDE a
        // sentence, so the sentence does not lose a word; an image that is a
        // block of its own goes entirely, because a line reading "a picture"
        // is noise rather than content. Word carries pictures as file:///
        // paths that mean nothing here, or as base64 data: URIs measured in
        // megabytes -- neither belongs in a note body, and uploading them
        // behind somebody's back is a surprise. A genuine image paste is
        // handled before any of this by imageFromClipboard.
        return escapeText(node.getAttribute("alt") || "");
      }
      if (tag === "A") {
        var href = node.getAttribute("href");
        return isSafeHref(href) ? "[" + kids + "](" + href.trim() + ")" : kids;
      }
      if (tag === "CODE" || tag === "KBD" || tag === "SAMP") {
        // Backticks around content that has just been escaped would show the
        // backslashes, since nothing inside a code span is markdown.
        return "`" + node.textContent.replace(/`/g, "") + "`";
      }
      if (!kids.trim()) return kids;
      if (tag === "STRONG" || tag === "B" || isBold(node)) return "**" + kids + "**";
      if (tag === "EM" || tag === "I" || isItalic(node)) return "*" + kids + "*";
      if (tag === "S" || tag === "STRIKE" || tag === "DEL") return "~~" + kids + "~~";
      return kids;
    }

    // Word does not write <strong>. It writes <span style="font-weight:700">,
    // and a paste that lost every bold in the document would be a paste that
    // did not do the thing it was added for.
    function isBold(node) {
      var weight = (node.style && node.style.fontWeight) || "";
      if (/^(?:bold|bolder)$/i.test(weight)) return true;
      return /^[5-9]00$/.test(weight);
    }
    function isItalic(node) {
      var style = (node.style && node.style.fontStyle) || "";
      return /^(?:italic|oblique)$/i.test(style);
    }

    function children(node, depth) {
      var out = "";
      for (var i = 0; i < node.childNodes.length; i++) {
        out += inline(node.childNodes[i], depth);
      }
      return out;
    }

    function listOf(node, depth, indent) {
      var ordered = node.tagName === "OL";
      var lines = [];
      var n = 0;
      for (var i = 0; i < node.children.length; i++) {
        var item = node.children[i];
        if (item.tagName !== "LI") continue;
        n += 1;

        var own = "";
        var nested = [];
        for (var j = 0; j < item.childNodes.length; j++) {
          var child = item.childNodes[j];
          if (child.nodeType === 1 && (child.tagName === "UL" || child.tagName === "OL")) {
            nested.push(child);
          } else {
            own += inline(child, depth + 1);
          }
        }
        var pad = new Array(indent + 1).join("  ");
        lines.push(pad + (ordered ? n + ". " : "- ") + hardBreaks(own, pad + "  "));
        nested.forEach(function (sub) {
          var inner = listOf(sub, depth + 1, indent + 1);
          if (inner) lines.push(inner);
        });
      }
      return lines.join("\n");
    }

    function tableOf(node, depth) {
      var rows = [].slice.call(node.querySelectorAll("tr"));
      if (!rows.length) return "";

      function cellsOf(row) {
        return [].slice.call(row.children).filter(function (cell) {
          return cell.tagName === "TD" || cell.tagName === "TH";
        });
      }

      var head = cellsOf(rows[0]);
      if (!head.length) return "";
      var width = head.length;
      if (width > 32 || rows.length > 200) return "";   // same ceilings render() has

      function text(cell) {
        // NOT escaping the pipes here. escapeText already did it on the way
        // through -- doing it again turned "x | y" into "x \\| y", which is a
        // literal backslash followed by a pipe that splits the cell anyway:
        // the exact bug the escaping exists to prevent, caused by preventing
        // it twice. Newlines collapse, because a row is one line of markdown.
        return softBreaks(children(cell, depth + 1)).replace(/\r?\n/g, " ");
      }

      var lines = ["| " + head.map(text).join(" | ") + " |"];
      lines.push("| " + head.map(function () { return "---"; }).join(" | ") + " |");
      for (var i = 1; i < rows.length; i++) {
        var cells = cellsOf(rows[i]).map(text);
        while (cells.length < width) cells.push("");
        lines.push("| " + cells.slice(0, width).join(" | ") + " |");
      }
      return lines.join("\n");
    }

    function block(node, depth) {
      if (depth > MAX_DEPTH || budget-- <= 0) return "";
      if (node.nodeType === 3) {
        var text = node.nodeValue.replace(/\s+/g, " ");
        return text.trim() ? escapeText(text) : "";
      }
      if (node.nodeType !== 1) return "";

      var tag = node.tagName;

      // Never. <style> and <script> have TEXT content, and Word pastes a
      // stylesheet the size of the document -- walking into either would put
      // CSS in the note.
      if (tag === "STYLE" || tag === "SCRIPT" || tag === "HEAD") return "";

      if (/^H[1-6]$/.test(tag)) {
        var level = Math.min(parseInt(tag[1], 10), 6);
        var heading = softBreaks(children(node, depth + 1));
        // render() shifts these down one -- the note's title owns h1 -- so
        // "# " here comes out as an h2, matching what typing "# " does.
        return heading ? new Array(level + 1).join("#") + " " + heading : "";
      }
      if (tag === "UL" || tag === "OL") return listOf(node, depth, 0);
      if (tag === "TABLE") return tableOf(node, depth);
      if (tag === "PRE") return "```\n" + node.textContent.replace(/\s+$/, "") + "\n```";
      if (tag === "BLOCKQUOTE") {
        return children(node, depth + 1).trim().split("\n").map(function (line) {
          return "> " + line;
        }).join("\n");
      }
      if (tag === "HR") return "---";

      // An inline element sitting where a block was expected -- an <a>, a
      // <b>, a <span> as a direct child of the clipboard's body, which is
      // exactly how Safari and Chrome hand over a copied link: no <p>
      // around it, just "<a href=…>text</a>". This used to walk straight
      // into its children and lose the element itself, so a pasted link
      // arrived as its bare text with no link in it, and "<b>x</b> and
      // <a>y</a>" came out as three paragraphs. (Slice 15D, case 18.)
      if (!isBlockTag(tag)) return hardBreaks(inline(node, depth));

      // Anything else: if it holds blocks, it is a container and its blocks are
      // what matter. If it holds only inline content, it is a paragraph.
      var hasBlock = false;
      for (var i = 0; i < node.childNodes.length; i++) {
        var child = node.childNodes[i];
        if (child.nodeType === 1 && isBlockTag(child.tagName)) { hasBlock = true; break; }
      }
      if (hasBlock) return container(node, depth);
      return hardBreaks(children(node, depth + 1));
    }

    // A node whose children mix blocks and loose inline runs -- the body of
    // the clipboard document itself, or a <div> Word wrapped around
    // everything. Each block is a paragraph of its own; each run of
    // consecutive inline children between them is ONE paragraph, not one
    // per node, which is what kept "<b>bold</b> and <a>link</a>" together.
    function container(node, depth) {
      var blocks = [];
      var run = "";
      function flush() {
        if (trimBreaks(run)) blocks.push(hardBreaks(run));
        run = "";
      }
      for (var j = 0; j < node.childNodes.length; j++) {
        var child = node.childNodes[j];
        if (child.nodeType === 1 && isBlockTag(child.tagName)) {
          flush();
          var text2 = block(child, depth + 1);
          if (text2 && text2.trim()) blocks.push(text2);
        } else if (child.nodeType === 1 && (child.tagName === "STYLE"
                   || child.tagName === "SCRIPT" || child.tagName === "HEAD")) {
          continue;   // same refusal block() makes; never walked into
        } else {
          run += inline(child, depth + 1);
        }
      }
      flush();
      return blocks.join("\n\n");
    }

    function isBlockTag(tag) {
      return /^(?:P|DIV|H[1-6]|UL|OL|LI|TABLE|PRE|BLOCKQUOTE|HR|SECTION|ARTICLE|MAIN|HEADER|FOOTER|ASIDE|FIGURE|TR|TBODY|THEAD)$/
        .test(tag);
    }

    // The body is a container like any other: its loose inline children
    // are gathered into paragraphs rather than each becoming one.
    return container(doc.body, 0).split(BREAK).join(" ").replace(/\n{3,}/g, "\n\n").trim();
  }

  window.lifedashPasteMarkdown = { htmlToMarkdown: htmlToMarkdown };
})();
