"""Télécharge depuis l'API Iconify les icônes du manager qui viennent de jeux libres et écrit
frontend/assets/js/aicons-iconify.js (les autres icônes animées viennent de Flux, voir build_icons.py).
- line-md (MIT, Vjacheslav Trushkin) : animées en SMIL (le trait se dessine), variante « -loop » pendant le travail.
- Jeux au trait (Lucide, Tabler, Iconoir, Hugeicons…) : fixes ; aicons.js et aicons.css leur ajoutent le même
  dessin du trait au survol (pathLength="1" sur chaque forme au trait).
- Logos en couleur (Tux) : gardent leurs couleurs (« color »), ni trait dessiné ni teinte au survol.
Les icônes choisies l'ont été parmi celles rassemblées dans tools/icons/iconify/ (ignoré par git).
Usage : python3 iconify.py   (sans dépendance)"""
import json, pathlib, re, urllib.request
OUT = pathlib.Path(__file__).parent.parent.parent / "frontend/assets/js/aicons-iconify.js"
LICENSES = {"line-md": "MIT", "lucide": "ISC", "tabler": "MIT", "iconoir": "MIT", "mingcute": "Apache-2.0", "ri": "Apache-2.0",
            "iconoven": "MIT", "fluent-mdl2": "MIT (Microsoft)", "mynaui": "MIT", "bi": "MIT", "iconmind": "MIT",
            "hugeicons": "MIT", "tdesign": "MIT", "logos": "CC0-1.0",
            "local": "logo officiel Steam Deck (Valve), marque déposée"}
# nom dans le manager (= icône du sprite ou client remplacé) : (icône, variante en boucle pendant le travail)
ICONS = {
    # actions et interface : line-md, animées
    "install":   ("line-md:download-outline", "line-md:download-outline-loop"),
    "eject":     ("line-md:upload-outline", "line-md:upload-outline-loop"),
    "trash":     ("line-md:trash", None),
    "settings":  ("line-md:cog", "line-md:cog-loop"),
    "shield":    ("line-md:security", None),
    "sync":      ("line-md:rotate-270", None),
    "save":      ("iconmind:save-game-outline-regular", None),
    "folders":   ("line-md:folder-twotone", None),
    # onglets et file : jeux au trait
    "cartridge": ("iconoven:game-cartridge", None),
    "display":   ("tdesign:system-setting", None),
    "tasks":     ("hugeicons:task-done-01", None),
    # prefix : Windows (wine) et Proton (atome)
    "windows":   ("bi:windows", None),
    "atom":      ("mynaui:atom", None),
    # clients : logos en couleur quand il y en a un
    "linux":     ("logos:linux-tux", None),
    "steambox":  ("local:steam", None),                 # logo Steam officiel (fichier local, voir local_icon) : couleurs propres
    "steamos":   ("local:steamos", None),               # logo SteamOS officiel (fichier local)
    "steamdeck": ("local:steamdeckFront", None),        # Steam Deck, de face : trait dessiné au survol, teinte du thème
    "batocera":  ("lucide:joystick", None),
    "server":    ("lucide:server", None),
    # console d'un jeu Switch (le « 2 » de la Switch 2 est du texte, voir consoleMark dans saves.js)
    "switch":    ("tabler:device-nintendo", None),
    # manettes : la vraie forme de la manette
    "xbox":      ("fluent-mdl2:xbox-controller", None),
    "dualsense": ("iconoir:playstation-gamepad", None),
    # essai, reconstruction
    "flask":     ("lucide:flask-round", None),
    "hammer":    ("lucide:hammer", None),
}
LOCAL_DIR = pathlib.Path(__file__).parent / "iconify"
STROKE_SCALE = 40   # les traits du SVG officiel (viewBox 1024 px) sont fins : x40 pour ~1 px à 24 px


def local_icon(name):
    """Icône fournie en SVG (tools/icons/iconify/<name>.svg) : blanc -> currentColor pour la teinte du thème,
    traits épaissis (viewBox large), même dessin du trait au survol que les icônes Iconify au trait."""
    src = (LOCAL_DIR / f"{name}.svg").read_text(encoding="utf-8")
    root = re.search(r"<svg\b[^>]*>(.*)</svg>", src, re.S)
    _, _, w, h = (float(v) for v in re.search(r'viewBox="([^"]+)"', src).group(1).split())
    body = root.group(1)
    # <symbol> repris par <use href="#…"> : déplié sur place (ownIds ne réécrit pas les href)
    symbols = {m.group(1): m.group(2) for m in re.finditer(r'<symbol\b[^>]*\bid="([^"]+)"[^>]*>(.*?)</symbol>', body, re.S)}
    body = re.sub(r"<symbol\b.*?</symbol>", "", body, flags=re.S)
    def unfold(m):
        attrs = dict(re.findall(r'(\w+)="([^"]*)"', m.group(1)))
        dx, dy = attrs.get("x", "0"), attrs.get("y", "0")
        return f'<g transform="translate({dx} {dy})">{symbols[attrs["href"].lstrip("#")]}</g>'
    body = re.sub(r"<use\b([^>]*)/>", unfold, body)
    if 'white' in body:      # SVG monochrome blanc (traits fins) : teinte du thème, traits épaissis
        body = re.sub(r'(fill|stroke)="white"', r'\1="currentColor"', body)
        body = re.sub(r'stroke-width="([\d.]+)"', lambda m: f'stroke-width="{float(m.group(1)) * STROKE_SCALE:.2f}"', body)
    return f'<g fill="none">{body}</g>', int(w), int(h)


got = {}
for pair in ICONS.values():
    for full in filter(None, pair):
        if full.startswith("local:"):
            got[full] = local_icon(full.split(":", 1)[1])
wanted = {}
for pair in ICONS.values():
    for full in filter(None, pair):
        if not full.startswith("local:"):
            prefix, name = full.split(":")
            wanted.setdefault(prefix, set()).add(name)
for prefix, names in wanted.items():
    req = urllib.request.Request(f"https://api.iconify.design/{prefix}.json?icons={','.join(sorted(names))}", headers={"User-Agent": "icon-fetch"})
    data = json.load(urllib.request.urlopen(req, timeout=30))
    for name in names:
        assert name in data["icons"], f"{prefix}:{name} introuvable"
        ic = data["icons"][name]
        w, h = ic.get("width", data.get("width", 16)), ic.get("height", data.get("height", 16))
        got[f"{prefix}:{name}"] = (ic["body"], w, h)


def drawable(body):
    """Formes au trait d'une icône fixe : pathLength="1" pour que la CSS puisse dessiner le trait."""
    return re.sub(r"<(path|circle|rect|line|polyline|polygon|ellipse)\b(?![^>]*pathLength)", r'<\1 pathLength="1"', body)


out = {}
# Couleur propre : un remplissage ou un trait autre que currentColor/none (dégradés compris), hors masques
# (line-md dessine ses masques en #fff/#000)
colored = lambda body: bool(re.search(r'(?:fill|stroke|stop-color)="(?!currentColor|none|freeze|remove)[^"]+"',
                                      re.sub(r"<mask\b.*?</mask>", "", body, flags=re.S)))
for key, (icon, loop) in ICONS.items():
    body, w, h = got[icon]
    animated = icon.startswith("line-md:")
    color = colored(body)
    stroked = 'stroke="currentColor"' in body               # formes pleines (MingCute…) : pas de trait à dessiner
    draw = not animated and stroked and not color
    out[key] = {"src": icon, "body": drawable(body) if draw else body,
                **({"vb": f"0 0 {w} {h}"} if (w, h) != (24, 24) else {}),
                **({"loop": got[loop][0]} if loop else {}), **({"draw": True} if draw else {}), **({"color": True} if color else {})}
used = sorted({v["src"].split(":")[0] for v in out.values()})
OUT.write_text("// aicons-iconify.js — GÉNÉRÉ par tools/icons/iconify.py (API Iconify), viewBox 0 0 24 24 sauf « vb ».\n"
               + "".join(f"// {p} : licence {LICENSES[p]}\n" for p in used)
               + "\nexport const ICONIFY = " + json.dumps(out, ensure_ascii=False, separators=(",", ":")) + ";\n")
print(OUT, OUT.stat().st_size, "octets")
