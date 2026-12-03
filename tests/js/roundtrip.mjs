/* Runs the editor's serializer outside a browser.
 *
 * Reads a JSON array of {name, tree} on stdin, where `tree` is the note's
 * rendered HTML already parsed into nodes by the Python side (html.parser is in
 * the stdlib; an HTML parser written in JS would be a second thing to get
 * wrong). Writes a JSON array of {name, markdown} on stdout.
 *
 * The shim below is the whole reason notes_serialize.js may not touch
 * document, selection, cloneNode or querySelector: every property it does use
 * has to be reimplemented here, and the list is deliberately short enough to
 * read in one screen.
 *
 * Node shapes in:
 *   {"type": "text", "text": "..."}
 *   {"type": "element", "tag": "UL", "attrs": {...}, "children": [...]}
 */

import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const here = dirname(fileURLToPath(import.meta.url));
const { serialize } = require(join(here, "..", "..", "app", "static", "notes_serialize.js"));

class TextNode {
  constructor(text) {
    this.nodeType = 3;
    this.textContent = text;
    this.childNodes = [];
  }
}

class ElementNode {
  constructor(tag, attrs, children) {
    this.nodeType = 1;
    this.tagName = tag.toUpperCase();
    this._attrs = attrs || {};
    this.childNodes = children || [];
    // A real <input> always has a boolean .checked; the serializer reads it
    // rather than the attribute, because in the browser the live property is
    // the only thing that reflects a box the user just ticked.
    if (this.tagName === "INPUT") this.checked = "checked" in this._attrs;
  }

  getAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this._attrs, name)
      ? this._attrs[name]
      : null;
  }

  get textContent() {
    return this.childNodes.map((child) => child.textContent).join("");
  }
}

function build(node) {
  if (node.type === "text") return new TextNode(node.text);
  return new ElementNode(node.tag, node.attrs, (node.children || []).map(build));
}

// The editor root: a plain element holding the parsed blocks.
function rootOf(tree) {
  return new ElementNode("div", {}, tree.map(build));
}

const input = JSON.parse(readFileSync(0, "utf8"));
const output = input.map((testCase) => ({
  name: testCase.name,
  markdown: serialize(rootOf(testCase.tree)),
}));
process.stdout.write(JSON.stringify(output));
