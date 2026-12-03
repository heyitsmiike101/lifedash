/* Syntax colouring for the code blocks in a rendered note.
 *
 * Why not highlight.js: this would be the app's second vendored dependency, for
 * four languages, and every one of those libraries works by building an HTML
 * string and assigning it to innerHTML. The whole security argument of this
 * dashboard is that a note body -- which an agent can write over the API --
 * never becomes markup that something other than markdown.py constructed.
 * Handing that text to a third-party string builder gives it up for a nicety.
 *
 * So: a tokenizer that emits DOM NODES. Every piece of the code goes through
 * document.createTextNode, and the only elements ever created are <span>s this
 * file makes itself with a fixed class name. There is no code path here that
 * can produce a tag, an attribute or an entity, whatever the note says.
 *
 * Adding a language is one entry in LANGS. Rules are tried in order at each
 * position, first match wins, so put the specific ones first -- a comment rule
 * has to beat the operator rule that would otherwise eat its slashes.
 */

(function () {
  "use strict";

  // Sticky so each rule can be tried AT a position rather than searched for.
  function rule(type, source) {
    return { type: type, re: new RegExp(source, "y") };
  }

  var NUM = "\\b(?:0[xXbB][0-9a-fA-F_]+|\\d[\\d_]*(?:\\.\\d+)?(?:[eE][+-]?\\d+)?)\\b";

  function words(list) {
    return "\\b(?:" + list.join("|") + ")\\b";
  }

  var LANGS = {
    python: [
      rule("com", "#[^\\n]*"),
      rule("str", "[rbuf]{0,2}(?:'''[\\s\\S]*?'''|\"\"\"[\\s\\S]*?\"\"\")"),
      rule("str", "[rbuf]{0,2}(?:'(?:\\\\.|[^'\\\\\\n])*'|\"(?:\\\\.|[^\"\\\\\\n])*\")"),
      rule("kw", words([
        "def", "class", "return", "if", "elif", "else", "for", "while", "in",
        "not", "and", "or", "import", "from", "as", "with", "try", "except",
        "finally", "raise", "yield", "lambda", "pass", "break", "continue",
        "global", "nonlocal", "assert", "del", "async", "await", "is",
      ])),
      rule("lit", words(["True", "False", "None", "self", "cls"])),
      rule("num", NUM),
    ],
    c: [
      rule("com", "//[^\\n]*"),
      rule("com", "/\\*[\\s\\S]*?\\*/"),
      rule("pre", "^[ \\t]*#[ \\t]*\\w+"),
      rule("str", "(?:'(?:\\\\.|[^'\\\\\\n])*'|\"(?:\\\\.|[^\"\\\\\\n])*\")"),
      rule("kw", words([
        "auto", "break", "case", "char", "const", "continue", "default", "do",
        "double", "else", "enum", "extern", "float", "for", "goto", "if",
        "inline", "int", "long", "register", "restrict", "return", "short",
        "signed", "sizeof", "static", "struct", "switch", "typedef", "union",
        "unsigned", "void", "volatile", "while",
      ])),
      rule("lit", words(["NULL", "true", "false"])),
      rule("num", NUM),
    ],
    json: [
      // A key is a string followed by a colon; matched as one unit so it can be
      // coloured differently from a value that happens to be a string too.
      rule("key", "\"(?:\\\\.|[^\"\\\\])*\"(?=\\s*:)"),
      rule("str", "\"(?:\\\\.|[^\"\\\\])*\""),
      rule("lit", words(["true", "false", "null"])),
      rule("num", "-?" + NUM),
    ],
    // YARA: rule files are mostly sections, string identifiers and modifiers,
    // and those are what carry the meaning when you are skim-reading one.
    yara: [
      rule("com", "//[^\\n]*"),
      rule("com", "/\\*[\\s\\S]*?\\*/"),
      rule("str", "\"(?:\\\\.|[^\"\\\\\\n])*\""),
      rule("str", "\\{[0-9a-fA-F?\\s\\[\\]\\-()|]+\\}"),      // hex string
      rule("str", "/(?:\\\\.|[^/\\\\\\n])+/[a-z]*"),          // regex string
      rule("kw", words([
        "rule", "private", "global", "import", "include", "meta", "strings",
        "condition",
      ])),
      rule("lit", words([
        "and", "or", "not", "any", "all", "them", "for", "of", "at", "in",
        "filesize", "entrypoint", "true", "false", "contains", "matches",
      ])),
      rule("mod", words([
        "nocase", "wide", "ascii", "fullword", "xor", "base64",
      ])),
      rule("var", "[$#@!][a-zA-Z0-9_*]*"),                    // string identifier
      rule("num", NUM),
    ],
  };

  // Aliases, so a fence written the way the language is usually written still
  // finds its rules. The class on the <pre> is whatever was typed after ```.
  var ALIASES = {
    py: "python", python3: "python", js: null,
    "c++": "c", cpp: "c", h: "c",
    yar: "yara", yara_rule: "yara",
  };

  function rulesFor(name) {
    var key = String(name || "").toLowerCase();
    if (Object.prototype.hasOwnProperty.call(ALIASES, key)) key = ALIASES[key];
    return (key && LANGS[key]) || null;
  }

  // Text in, coloured nodes out. Split from the tile pass so the EDITOR can
  // colour its blocks through the same grammars: it hands text over, gets a
  // fragment back, and decides for itself how to swap it in around a live
  // caret. Same guarantee either way -- every character goes through
  // createTextNode, and the only elements made are these spans.
  function fragmentOf(text, rules) {
    var out = document.createDocumentFragment();
    var plain = "";
    var i = 0;

    function flushPlain() {
      if (!plain) return;
      out.appendChild(document.createTextNode(plain));
      plain = "";
    }

    while (i < text.length) {
      var matched = null;
      for (var r = 0; r < rules.length; r++) {
        rules[r].re.lastIndex = i;
        var found = rules[r].re.exec(text);
        // Zero-length matches would spin forever; treat them as no match.
        if (found && found[0].length) { matched = { type: rules[r].type, text: found[0] }; break; }
      }
      if (!matched) { plain += text[i]; i += 1; continue; }
      flushPlain();
      var span = document.createElement("span");
      span.className = "hl-" + matched.type;
      span.textContent = matched.text;     // never innerHTML: see the header
      out.appendChild(span);
      i += matched.text.length;
    }
    flushPlain();
    return out;
  }

  function highlight(code, rules) {
    var out = fragmentOf(code.textContent, rules);
    code.textContent = "";
    code.appendChild(out);
    code.dataset.highlighted = "1";
  }

  function run(root) {
    var scope = root && root.querySelectorAll ? root : document;
    // Rendered tiles only. The EDITOR's blocks are coloured too, but by
    // notes.js through fragmentFor below -- painting around a live caret is
    // the editor's problem to solve, not this file's.
    scope.querySelectorAll(".note-tile-body pre[class*='lang-'] > code")
      .forEach(function (code) {
        if (code.dataset.highlighted === "1") return;
        var name = (code.parentNode.className.match(/lang-([\w+#-]+)/) || [])[1];
        var rules = rulesFor(name);
        if (rules) highlight(code, rules);
      });
  }

  // For the editor (notes.js): text and a language name in, coloured nodes or
  // null out. Null means "no grammar for that" and the caller keeps its text.
  window.lifedashHighlight = {
    fragmentFor: function (text, lang) {
      var rules = rulesFor(lang);
      return rules ? fragmentOf(String(text), rules) : null;
    },
  };

  document.addEventListener("DOMContentLoaded", function () { run(document); });
  // The wall is replaced wholesale after every write, so the code blocks in the
  // response have never been through this.
  document.body.addEventListener("htmx:afterSettle", function (e) {
    run(e.target && e.target.querySelectorAll ? e.target : document);
  });
  run(document);
})();
