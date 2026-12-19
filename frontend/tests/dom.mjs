// DOM simulé, juste assez pour charger les modules de l'interface dans Node (aucune dépendance) :
// arbre, attributs, classes, dataset, recherche par id, classe, attribut ou balise. Pas de mise en page ni de CSS.
// À importer avant tout module de assets/js.

class ClassList {
  constructor(node) { this.node = node; }
  get list() { return this.node.className.split(/\s+/).filter(Boolean); }
  set list(names) { this.node.className = names.join(" "); }
  contains(c) { return this.list.includes(c); }
  add(...names) { this.list = [...new Set([...this.list, ...names])]; }
  remove(...names) { this.list = this.list.filter((c) => !names.includes(c)); }
  toggle(c, on = !this.contains(c)) { on ? this.add(c) : this.remove(c); return on; }
}

const camel = (name) => name.replace(/-(\w)/g, (_, c) => c.toUpperCase());

// Sélecteur simple : balise, #id, .classe et [attribut] ou [attribut=valeur] accolés
function matchesOne(node, selector) {
  const parts = selector.match(/^[\w*]+|#[\w-]+|\.[\w-]+|\[[^\]]+\]/g) || [];
  return parts.length > 0 && parts.every((p) => {
    if (p[0] === "#") return node.id === p.slice(1);
    if (p[0] === ".") return node.classList.contains(p.slice(1));
    if (p[0] === "[") {
      const [name, value] = p.slice(1, -1).split("=");
      const got = node.getAttribute(name);
      return value === undefined ? got !== null : got === value.replace(/["']/g, "");
    }
    return p === "*" || node.tagName.toLowerCase() === p.toLowerCase();
  });
}

class Node {
  constructor(tag = "div") {
    Object.assign(this, { tagName: tag.toUpperCase(), id: "", className: "", childNodes: [], parentElement: null, attributes: {},
      dataset: {}, style: { setProperty() {} }, hidden: false, disabled: false, value: "", title: "", text: "", listeners: {} });
    this.classList = new ClassList(this);
  }
  get children() { return this.childNodes.filter((c) => c instanceof Node); }
  get firstChild() { return this.childNodes[0] ?? null; }
  get lastChild() { return this.childNodes.at(-1) ?? null; }
  get isConnected() { return true; }
  get textContent() { return this.text + this.childNodes.map((c) => (c instanceof Node ? c.textContent : c)).join(""); }
  set textContent(value) { this.childNodes = []; this.text = String(value ?? ""); }
  set innerHTML(value) { this.childNodes = []; this.html = value; }
  get innerHTML() { return this.html ?? ""; }
  append(...nodes) { for (const n of nodes) { if (n instanceof Node) n.parentElement = this; this.childNodes.push(n instanceof Node ? n : String(n)); } }
  appendChild(node) { this.append(node); return node; }
  prepend(...nodes) { const rest = this.childNodes; this.childNodes = []; this.append(...nodes, ...rest); }
  insertBefore(node) { this.prepend(node); return node; }
  replaceChildren(...nodes) { this.childNodes = []; this.text = ""; this.append(...nodes); }
  remove() { const p = this.parentElement; if (p) p.childNodes = p.childNodes.filter((c) => c !== this); }
  setAttribute(name, value) { name.startsWith("data-") ? this.dataset[camel(name.slice(5))] = String(value) : name === "class" ? this.className = String(value) : this.attributes[name] = String(value); }
  getAttribute(name) { return (name.startsWith("data-") ? this.dataset[camel(name.slice(5))] : name === "class" ? this.className : this.attributes[name]) ?? null; }
  removeAttribute(name) { delete this.attributes[name]; }
  toggleAttribute(name, on = !(name in this.attributes)) { on ? this.setAttribute(name, "") : this.removeAttribute(name); return on; }
  addEventListener(type, run) { (this.listeners[type] ??= []).push(run); }
  removeEventListener() {}
  *walk() { for (const c of this.children) { yield c; yield* c.walk(); } }
  querySelectorAll(selector) {
    const last = (s) => s.trim().split(/[\s>]+/).at(-1);        // « a > b » : seul le dernier terme compte
    return [...this.walk()].filter((n) => selector.split(",").some((s) => matchesOne(n, last(s))));
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }
  closest(selector) { for (let n = this; n; n = n.parentElement) if (matchesOne(n, selector)) return n; return null; }
  contains(node) { return node === this || [...this.walk()].includes(node); }
  getBoundingClientRect() { return { left: 0, right: 0, top: 0, bottom: 0, width: 0, height: 0 }; }
  focus() {} blur() {} click() { this.onclick?.({ stopPropagation() {}, preventDefault() {}, target: this }); }
  showModal() { this.open = true; } close() { this.open = false; } scrollIntoView() {}
  pauseAnimations() {} unpauseAnimations() {} setCurrentTime() {}
}

const byId = new Map();
const body = new Node("body");
export const document = Object.assign(new Node("html"), {
  body, documentElement: new Node("html"), hidden: false, activeElement: null,
  createElement: (tag) => new Node(tag), createElementNS: (_, tag) => new Node(tag), createTextNode: (t) => String(t),
  // Élément de index.html : créé à la première demande, toujours le même ensuite
  getElementById(id) {
    if (!byId.has(id)) { const n = new Node("div"); n.id = id; body.append(n); byId.set(id, n); }
    return byId.get(id);
  },
});

const stored = new Map();
class Observer { observe() {} disconnect() {} unobserve() {} }
export const calls = [];            // requêtes envoyées : [méthode, chemin]
export const replies = new Map();   // réponse par chemin (sans les paramètres)

Object.assign(globalThis, {
  document, Node, innerWidth: 1400, innerHeight: 900, scrollTo() {}, confirm: () => true, alert() {},
  Option: class extends Node { constructor(text, value) { super("option"); this.textContent = text; this.value = value; } },
  localStorage: { getItem: (k) => stored.get(k) ?? null, setItem: (k, v) => stored.set(k, String(v)), removeItem: (k) => stored.delete(k) },
  matchMedia: () => ({ matches: true, addEventListener() {} }),       // animations coupées
  requestAnimationFrame: () => 0, cancelAnimationFrame() {}, getComputedStyle: () => ({ getPropertyValue: () => "" }),
  ResizeObserver: Observer, IntersectionObserver: Observer, MutationObserver: Observer,
  addEventListener() {}, removeEventListener() {}, setInterval: () => 0,
  fetch: async (url, { method = "GET" } = {}) => {
    const path = String(url);
    calls.push([method, path]);
    const reply = replies.get(path.split("?")[0]) ?? {};
    return { ok: true, status: 200, json: async () => reply, blob: async () => new Blob(), text: async () => "" };
  },
});
globalThis.window = globalThis;
// Les minuteries longues (actualisation des tâches…) ne doivent pas garder le test en vie
const { setTimeout: timer } = globalThis;
globalThis.setTimeout = (run, ms, ...args) => { const t = timer(run, ms, ...args); if (ms >= 1000) t.unref(); return t; };

export const tick = () => new Promise((resolve) => setTimeout(resolve, 5));
