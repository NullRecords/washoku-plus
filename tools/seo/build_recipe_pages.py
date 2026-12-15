#!/usr/bin/env python3
"""Build static recipe pages for washokuplus.com from the app's recipe catalog.

Source: the WashokuPlus app catalog (the same one Sprout's Kitchen Shorts use
through Signal Studio's WASHOKU_CATALOG_ROOT):
  Resources/recipe-drafts.json   ingredients + steps per recipe id
  Data/Seed/SeedData.swift       display name, cuisine, meal type, nutrition, prep time, tags

Output (under docs/, served by GitHub Pages):
  docs/recipes/<slug>.html       one page per recipe, with Recipe JSON-LD
  docs/recipes/index.html        list of all recipes
  docs/sitemap.xml               existing URLs kept, recipe URLs added, lastmod everywhere

Stdlib only. Usage:
  python3 tools/seo/build_recipe_pages.py [--catalog "~/Projects/NullRecords/Washoku Plus/WashokuPlus"]
WASHOKU_CATALOG_ROOT is honoured when --catalog is not given. Re-run it after the
app's catalog changes, then commit docs/recipes and docs/sitemap.xml.
"""
from __future__ import annotations

import argparse
from datetime import date
import html
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DOCS = REPO / "docs"
OUT = DOCS / "recipes"
SITEMAP = DOCS / "sitemap.xml"
SITE = "https://www.washokuplus.com"
APP_STORE = "https://apps.apple.com/il/app/washokuplus/id6771856203"
YOUTUBE = "https://www.youtube.com/channel/UCFzXI3UWKU6DwMv8QF_WdBA"
OG_DEFAULT = f"{SITE}/assets/images/og-washoku-plus.svg"
SM_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"

CUISINES = {
    "japanese": "Japanese",
    "korean": "Korean",
    "thaiVietnamese": "Thai & Vietnamese",
    "mexican": "Mexican",
    "mediterranean": "Mediterranean",
    "simpleAmerican": "American",
    "vegetarian": "Japanese",  # app's "vegetarian" bucket has no regional cuisine; WashokuPlus is Japanese-inspired
}


def esc(v) -> str:
    return html.escape(str(v if v is not None else ""), quote=True)


def slug_of(name: str) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", name.lower()))


def parse_seed(path: Path) -> dict[str, dict]:
    """Pull meal("Name", cuisine: .x, type: .y, ..., calories: n, ... prep: n, tags: [...]) from SeedData.swift."""
    src = path.read_text(encoding="utf-8")
    starts = [m.start() for m in re.finditer(r'\bmeal\("', src)]
    meals = {}
    for i, start in enumerate(starts):
        chunk = src[start: starts[i + 1] if i + 1 < len(starts) else len(src)]
        head = re.match(r'meal\("([^"]+)",\s*cuisine:\s*\.(\w+),\s*type:\s*\.(\w+)', chunk)
        if not head:
            continue
        name, cuisine, mtype = head.groups()
        nums = {k: float(v) for k, v in re.findall(r"\b(calories|protein|carbs|fat|sodium|prep):\s*([\d.]+)", chunk)}
        tags_m = re.search(r"tags:\s*\[([^\]]*)\]", chunk)
        warn_m = re.search(r"warnings:\s*\[([^\]]*)\]", chunk)
        meals["recipe_" + slug_of(name)] = {
            "name": name,
            "cuisine": cuisine,
            "type": mtype,
            "nums": nums,
            "tags": re.findall(r'"([^"]+)"', tags_m.group(1)) if tags_m else [],
            "warnings": re.findall(r'"([^"]+)"', warn_m.group(1)) if warn_m else [],
            "vegetarian": bool(re.search(r"vegetarian:\s*true", chunk)),
            "pescatarian": bool(re.search(r"pescatarian:\s*true", chunk)),
        }
    return meals


def title_from_id(rid: str) -> str:
    return " ".join(w[:1].upper() + w[1:] for w in rid.removeprefix("recipe_").split("-"))


UNIT_WORDS = {"cup", "cups", "head", "heads", "handful", "large", "medium", "small", "tbsp", "tsp",
              "tablespoon", "tablespoons", "teaspoon", "teaspoons", "clove", "cloves", "can", "cans", "slice", "slices"}


def ingredient_line(item: dict) -> str:
    """'1' + 'Rice' + prep 'cup' -> '1 cup rice'; '2 medium' + 'Carrots' + 'Julienned' -> '2 medium carrots, julienned'."""
    qty = str(item.get("displayQuantity") or "").strip()
    name = str(item.get("displayName") or "").strip()
    prep = str(item.get("preparation") or "").strip().rstrip(".")
    if prep.lower() in ("none", "n/a", "null"):
        prep = ""
    if prep.lower() in UNIT_WORDS:
        qty, prep = f"{qty} {prep.lower()}".strip(), ""
    if qty and name[:1].isupper() and not name[:2].isupper():
        name = name[:1].lower() + name[1:]
    line = f"{qty} {name}".strip()
    if prep:
        line += f", {prep[:1].lower() + prep[1:]}"
    return line


def split_step(text: str) -> tuple[str, str]:
    """'Cook the beef. Heat a skillet...' -> ('Cook the beef', full text) when the lead sentence is short."""
    m = re.match(r"^([^.!?]{3,48})[.!?]\s+(.+)$", text.strip())
    return (m.group(1), text.strip()) if m else ("", text.strip())


def fmt_num(n: float) -> str:
    return str(int(n)) if float(n).is_integer() else f"{n:g}"


def describe(r: dict) -> str:
    n = r["nums"]
    text = f"{r['name']}: an easy {r['cuisine_label']}-inspired {r['meal_type'].lower()} from WashokuPlus"
    text += f", ready in about {fmt_num(n['prep'])} minutes." if n.get("prep") else "."
    per = [f"{fmt_num(n['calories'])} calories"] if n.get("calories") else []
    per += [f"{fmt_num(n['protein'])} g protein"] if n.get("protein") else []
    if per:
        text += f" About {' and '.join(per)} per serving."
    tail = " Ingredients and step-by-step instructions."
    return text + tail if len(text + tail) <= 160 else text


def json_ld(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2).replace("</", "<\\/")


def header(prefix: str, current: str = "") -> str:
    return f"""<header class="site-header">
  <nav class="shell nav">
    <a class="brand" href="{prefix}index.html" aria-label="Washoku Plus home">
      <span class="logo-dot" aria-hidden="true"></span>
      <span>Washoku <strong>Plus</strong></span>
    </a>
    <button class="menu-button" aria-expanded="false" aria-controls="nav-links">Menu</button>
    <div class="nav-links" id="nav-links">
      <a href="{prefix}index.html#approach">Approach</a>
      <a href="{prefix}recipes/index.html"{' aria-current="page"' if current == 'recipes' else ''}>Recipes</a>
      <a href="{prefix}menu.html">Menu</a>
      <a href="{prefix}sprout-kitchen.html">Kitchen Game</a>
      <a href="{YOUTUBE}" target="_blank" rel="noopener">Watch on YouTube</a>
      <a href="{APP_STORE}" target="_blank" rel="noopener" class="nav-cta">App Store</a>
    </div>
  </nav>
</header>"""


def footer(prefix: str) -> str:
    return f"""<footer class="site-footer">
  <div class="shell footer-grid">
    <div><strong>Washoku Plus</strong><p>Balanced meals. Better patterns. Calmer health.</p><p>A NullRecords product.</p></div>
    <div>
      <a href="{prefix}index.html#approach">Approach</a>
      <a href="{prefix}recipes/index.html">Recipes</a>
      <a href="{prefix}menu.html">Menu</a>
      <a href="{prefix}sprout-kitchen.html">Kitchen Game</a>
      <a href="{YOUTUBE}" target="_blank" rel="noopener">Watch on YouTube</a>
      <a href="{APP_STORE}" target="_blank" rel="noopener">App Store</a>
      <a href="{prefix}sources-methodology.html">Sources &amp; Methodology</a>
      <a href="{prefix}privacy.html">Privacy</a>
      <a href="{prefix}support.html">Support</a>
    </div>
  </div>
</footer>"""


STYLE = """  <style>
    .recipe-main{padding:3.5rem 0 5rem}
    .recipe-card{max-width:900px;margin:auto;text-align:left}
    .recipe-card h1{font-size:clamp(2.3rem,5vw,4.2rem);max-width:18ch}
    .recipe-hero-img{display:block;width:min(100%,420px);height:auto;margin:1rem auto 1.5rem;border-radius:24px;background:var(--warm)}
    .recipe-facts{display:flex;flex-wrap:wrap;gap:.5rem;margin:1rem 0 1.5rem;padding:0;list-style:none}
    .recipe-facts li{padding:.4rem .85rem;border-radius:999px;background:rgba(18,59,42,.08);color:var(--moss);font-weight:700;font-size:.88rem}
    .recipe-card h2{font-size:clamp(1.6rem,3vw,2.4rem);margin-top:2rem}
    .recipe-card ul,.recipe-card ol{padding-left:1.3rem}
    .recipe-card li{margin-bottom:.55rem}
    .recipe-steps li::marker{color:var(--clay);font-weight:800}
    .recipe-note{color:#657769;font-size:.92rem}
    .recipe-cta{margin-top:2.5rem;padding:1.5rem;border-radius:24px;background:rgba(18,59,42,.06);border:1px solid rgba(18,59,42,.12);text-align:center}
    .recipe-cta .hero-actions{justify-content:center;margin:1rem 0 0}
    .recipe-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:1rem;margin-top:2rem}
    .recipe-tile{display:block;text-decoration:none;background:rgba(255,255,255,.8);border:1px solid rgba(20,53,40,.1);border-radius:22px;padding:1rem;box-shadow:0 12px 30px rgba(35,45,32,.06)}
    .recipe-tile img{display:block;width:100%;height:170px;object-fit:contain;margin-bottom:.6rem}
    .recipe-tile h3{font-size:1.2rem;margin-bottom:.3rem}
    .recipe-tile p{margin:0;font-size:.88rem;color:var(--ink-2)}
  </style>"""


def head(title: str, desc: str, url: str, image: str, og_type: str, ld_blocks: list, prefix: str) -> str:
    lds = "\n".join(f'  <script type="application/ld+json">\n{json_ld(b)}\n  </script>' for b in ld_blocks)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>{esc(title)}</title>
  <meta name="description" content="{esc(desc)}">
  <meta name="theme-color" content="#123B2A">
  <link rel="canonical" href="{url}">
  <meta name="apple-itunes-app" content="app-id=6771856203">
  <meta property="og:type" content="{og_type}">
  <meta property="og:url" content="{url}">
  <meta property="og:site_name" content="Washoku Plus">
  <meta property="og:title" content="{esc(title)}">
  <meta property="og:description" content="{esc(desc)}">
  <meta property="og:image" content="{esc(image)}">
  <meta name="twitter:card" content="summary_large_image">
  <meta name="twitter:title" content="{esc(title)}">
  <meta name="twitter:description" content="{esc(desc)}">
  <meta name="twitter:image" content="{esc(image)}">
  <link rel="icon" href="{prefix}assets/images/favicon.svg">
  <link rel="stylesheet" href="{prefix}assets/css/styles.css">
  <script defer src="{prefix}assets/js/app.js"></script>
{STYLE}
{lds}
</head>"""


def render_recipe(r: dict) -> str:
    url = f"{SITE}/recipes/{r['slug']}.html"
    image_abs = f"{SITE}/assets/images/recipe-generated/{r['slug']}.png" if r["image"] else ""
    n = r["nums"]
    title = f"{r['name']} Recipe — Easy {r['style']} Home Cooking | WashokuPlus"
    desc = r["description"]

    steps_ld = []
    for i, step in enumerate(r["steps"], 1):
        name, text = split_step(step)
        s = {"@type": "HowToStep", "position": i, "text": text, "url": f"{url}#step-{i}"}
        if name:
            s["name"] = name
        steps_ld.append(s)

    recipe = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "name": r["name"],
        "description": desc,
        "url": url,
        "mainEntityOfPage": url,
        "author": {"@type": "Organization", "name": "WashokuPlus", "url": SITE + "/"},
        "publisher": {"@type": "Organization", "name": "WashokuPlus", "url": SITE + "/"},
        "recipeCuisine": r["cuisine_label"],
        "recipeCategory": r["meal_type"],
        "recipeIngredient": r["ingredient_lines"],
        "recipeInstructions": steps_ld,
        "keywords": ", ".join([r["name"], f"{r['cuisine_label']} recipe", "easy home cooking", "WashokuPlus", *r["tags"]]),
    }
    if r["updated"]:
        recipe["datePublished"] = r["updated"]
    if image_abs:
        recipe["image"] = [image_abs]
    if n.get("prep"):
        recipe["totalTime"] = f"PT{int(n['prep'])}M"
    nutrition = {"@type": "NutritionInformation", "servingSize": "1 serving"}
    if n.get("calories"):
        nutrition["calories"] = f"{fmt_num(n['calories'])} calories"
    for key, field, unit in (("protein", "proteinContent", "g"), ("carbs", "carbohydrateContent", "g"),
                             ("fat", "fatContent", "g"), ("sodium", "sodiumContent", "mg")):
        if n.get(key):
            nutrition[field] = f"{fmt_num(n[key])} {unit}"
    if len(nutrition) > 2:
        recipe["nutrition"] = nutrition
    if r["vegetarian"]:
        recipe["suitableForDiet"] = "https://schema.org/VegetarianDiet"

    crumbs = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Washoku Plus", "item": SITE + "/"},
            {"@type": "ListItem", "position": 2, "name": "Recipes", "item": f"{SITE}/recipes/"},
            {"@type": "ListItem", "position": 3, "name": r["name"], "item": url},
        ],
    }

    facts = [r["cuisine_label"], r["meal_type"]]
    if n.get("prep"):
        facts.append(f"About {fmt_num(n['prep'])} min")
    if n.get("calories"):
        facts.append(f"~{fmt_num(n['calories'])} kcal")
    if n.get("protein"):
        facts.append(f"{fmt_num(n['protein'])} g protein")
    facts += [t for t in r["tags"] if t not in facts]

    ing_rows = []
    for line, note in zip(r["ingredient_lines"], r["ingredient_notes"]):
        note_html = f' <span class="recipe-note">({esc(note)})</span>' if note else ""
        ing_rows.append(f"        <li>{esc(line)}{note_html}</li>")
    ingredients = "\n".join(ing_rows)
    steps = "\n".join(f'        <li id="step-{i}">{esc(s)}</li>' for i, s in enumerate(r["steps"], 1))
    nut_rows = []
    for key, label, unit in (("calories", "Calories", ""), ("protein", "Protein", " g"), ("carbs", "Carbohydrates", " g"),
                             ("fat", "Fat", " g"), ("sodium", "Sodium", " mg")):
        if n.get(key):
            nut_rows.append(f"<li><strong>{label}:</strong> {fmt_num(n[key])}{unit}</li>")
    nutrition_html = (
        f"""
      <h2>Nutrition (estimated, per serving)</h2>
      <ul>{''.join(nut_rows)}</ul>
      <p class="recipe-note">Estimates from the WashokuPlus app's meal templates, not lab values. See <a href="../sources-methodology.html">Sources &amp; Methodology</a>.</p>"""
        if nut_rows else ""
    )
    warnings = "".join(f"<li>{esc(w)}</li>" for w in r["warnings"])
    warnings_html = f"\n      <h2>Allergy notes</h2>\n      <ul>{warnings}</ul>" if warnings else ""
    img_html = (
        f'\n      <img class="recipe-hero-img" src="../assets/images/recipe-generated/{esc(r["slug"])}.png" alt="{esc(r["name"])}, finished dish" width="420" height="420">'
        if r["image"] else ""
    )

    return f"""{head(title, desc, url, image_abs or OG_DEFAULT, "article", [recipe, crumbs], "../")}
<body>
{header("../", "recipes")}

<main class="recipe-main shell">
  <article class="waitlist-card recipe-card">
    <p class="eyebrow"><a href="index.html">Recipes</a> · {esc(r["cuisine_label"])}</p>
    <h1>{esc(r["name"])}</h1>
    <p class="lead">{esc(desc)}</p>{img_html}
    <ul class="recipe-facts">{''.join(f'<li>{esc(f)}</li>' for f in facts)}</ul>

    <h2>Ingredients</h2>
    <ul class="recipe-ingredients">
{ingredients}
    </ul>

    <h2>Steps</h2>
    <ol class="recipe-steps">
{steps}
    </ol>
{nutrition_html}{warnings_html}

    <section class="recipe-cta" aria-labelledby="cta-heading">
      <h2 id="cta-heading">Plan meals like this in WashokuPlus</h2>
      <p>Build a balanced week around recipes like {esc(r["name"])}, with allergy-aware swaps and gentle nutrition insights. Sprout cooks a new recipe every day on YouTube.</p>
      <div class="hero-actions">
        <a class="button primary" href="{APP_STORE}" target="_blank" rel="noopener">Download on the App Store</a>
        <a class="button secondary" href="{YOUTUBE}" target="_blank" rel="noopener">Watch on YouTube</a>
      </div>
    </section>
    <p class="recipe-note">This recipe is educational and not medical advice. Check labels for allergens.</p>
    <p><a class="button secondary" href="index.html">All recipes</a></p>
  </article>
</main>

{footer("../")}
</body>
</html>
"""


def render_index(recipes: list[dict]) -> str:
    url = f"{SITE}/recipes/"
    title = "Easy Japanese & Washoku-Style Recipes | WashokuPlus"
    desc = f"{len(recipes)} easy, balanced home-cooking recipes from the WashokuPlus app, with ingredients, steps and estimated nutrition. Watch Sprout cook them on YouTube."
    item_list = {
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": "WashokuPlus recipes",
        "itemListElement": [
            {"@type": "ListItem", "position": i, "url": f"{SITE}/recipes/{r['slug']}.html", "name": r["name"]}
            for i, r in enumerate(recipes, 1)
        ],
    }
    tiles = []
    for r in recipes:
        img = (f'<img src="../assets/images/recipe-generated/{esc(r["slug"])}.png" alt="{esc(r["name"])}" loading="lazy">'
               if r["image"] else "")
        meta = " · ".join(x for x in [r["cuisine_label"], r["meal_type"],
                                       f"{fmt_num(r['nums']['prep'])} min" if r["nums"].get("prep") else ""] if x)
        tiles.append(f'    <a class="recipe-tile" href="{esc(r["slug"])}.html">{img}<h3>{esc(r["name"])}</h3><p>{esc(meta)}</p></a>')
    return f"""{head(title, desc, url, OG_DEFAULT, "website", [item_list], "../")}
<body>
{header("../", "recipes")}

<main class="recipe-main shell">
  <section class="section-heading">
    <p class="eyebrow">Sprout's Kitchen recipes</p>
    <h1 style="max-width:none">Easy Japanese &amp; Washoku-style recipes</h1>
    <p class="lead">Balanced home cooking from the WashokuPlus app: protein, plants, a smart starch and bright flavors. Sprout cooks one every day on <a href="{YOUTUBE}" target="_blank" rel="noopener">YouTube</a>.</p>
    <div class="hero-actions" style="justify-content:center">
      <a class="button primary" href="{APP_STORE}" target="_blank" rel="noopener">Download on the App Store</a>
      <a class="button secondary" href="{YOUTUBE}" target="_blank" rel="noopener">Watch on YouTube</a>
    </div>
  </section>
  <div class="recipe-grid">
{chr(10).join(tiles)}
  </div>
</main>

{footer("../")}
</body>
</html>
"""


def load_recipes(catalog: Path) -> list[dict]:
    drafts = json.loads((catalog / "Resources" / "recipe-drafts.json").read_text(encoding="utf-8"))
    seed = parse_seed(catalog / "Data" / "Seed" / "SeedData.swift")
    images = {p.stem for p in (DOCS / "assets" / "images" / "recipe-generated").glob("*.png")}
    recipes = []
    for rid, d in sorted(drafts.items()):
        steps = [str(s).strip() for s in (d.get("steps") or []) if str(s).strip()]
        items = [i for i in (d.get("ingredients") or []) if isinstance(i, dict) and i.get("displayName")]
        if not steps or not items:
            continue
        slug = rid.removeprefix("recipe_")
        if not re.match(r"^[a-z0-9][a-z0-9-]*$", slug):
            continue
        s = seed.get(rid, {})
        cuisine_key = s.get("cuisine", "japanese")
        recipes.append({
            "id": rid,
            "slug": slug,
            "name": s.get("name") or title_from_id(rid),
            "cuisine_label": CUISINES.get(cuisine_key, "Japanese"),
            "style": "Japanese" if CUISINES.get(cuisine_key, "Japanese") == "Japanese" else "Washoku-Style",
            "meal_type": (s.get("type") or "meal").title(),
            "nums": s.get("nums", {}),
            "tags": s.get("tags", []),
            "warnings": s.get("warnings", []),
            "vegetarian": s.get("vegetarian", False),
            "ingredients": items,
            "ingredient_lines": [ingredient_line(i) for i in items],
            "ingredient_notes": [str(i.get("notes") or "").strip() for i in items],
            "steps": steps,
            "image": slug in images,
            "updated": str(d.get("updatedAt") or "")[:10],
        })
    # Catalog near-duplicates that differ only by "and"/"with" are one dish: keep one page (prefer one with a photo).
    by_key: dict[frozenset, dict] = {}
    for r in recipes:
        key = frozenset(re.findall(r"[a-z]+", r["slug"])) - {"and", "with"}
        if key in by_key and (by_key[key]["image"] or not r["image"]):
            print(f"skip near-duplicate {r['slug']} (same dish as {by_key[key]['slug']})", file=sys.stderr)
            continue
        if key in by_key:
            print(f"skip near-duplicate {by_key[key]['slug']} (same dish as {r['slug']})", file=sys.stderr)
        by_key[key] = r
    recipes = sorted(by_key.values(), key=lambda r: r["name"].lower())
    for r in recipes:
        r["description"] = describe(r)
    return recipes


_GIT: dict = {}


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def git_lastmod(path: Path) -> str:
    """Last commit date of path; today if it has uncommitted changes (it ships with the next push)."""
    if not _GIT:
        _GIT["dirty"] = {line[3:].strip().strip('"') for line in _git("status", "--porcelain", "-uall").splitlines()}
        _GIT["shallow"] = _git("rev-parse", "--is-shallow-repository").strip() == "true"
    rel = path.resolve().relative_to(REPO).as_posix()
    if rel in _GIT["dirty"]:
        return date.today().isoformat()
    if _GIT["shallow"]:
        return ""  # CI checkout: every file would get the last commit's date
    out = _git("log", "-1", "--format=%cs", "--", rel).strip()
    return out if re.match(r"^\d{4}-\d{2}-\d{2}$", out) else ""


def update_sitemap(recipes: list[dict]) -> int:
    ns = {"sm": SM_NS}
    entries = []
    if SITEMAP.exists():
        for url in ET.parse(SITEMAP).getroot().findall("sm:url", ns):
            e = {c.tag.split("}")[1]: (c.text or "").strip() for c in url}
            if e.get("loc", "").startswith(f"{SITE}/recipes/"):
                continue
            entries.append(e)
    for e in entries:
        rel = e["loc"].replace(SITE, "", 1).lstrip("/") or "index.html"
        if rel.endswith("/"):
            rel += "index.html"
        f = DOCS / rel
        if f.exists():
            lm = git_lastmod(f)
            if lm and lm > e.get("lastmod", ""):
                e["lastmod"] = lm
    newest = max((r["updated"] for r in recipes if r["updated"]), default="")
    idx = {"loc": f"{SITE}/recipes/"}
    if newest:
        idx["lastmod"] = newest
    entries.append(idx)
    for r in recipes:
        e = {"loc": f"{SITE}/recipes/{r['slug']}.html"}
        if r["updated"]:
            e["lastmod"] = r["updated"]
        entries.append(e)
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', f'<urlset xmlns="{SM_NS}">']
    for e in entries:
        lines.append("  <url>")
        lines.append(f"    <loc>{html.escape(e['loc'], quote=False)}</loc>")
        for k in ("lastmod", "changefreq", "priority"):
            if e.get(k):
                lines.append(f"    <{k}>{html.escape(e[k], quote=False)}</{k}>")
        lines.append("  </url>")
    lines.append("</urlset>")
    SITEMAP.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(entries)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--catalog", default=os.environ.get("WASHOKU_CATALOG_ROOT") or "~/Projects/NullRecords/Washoku Plus/WashokuPlus")
    args = ap.parse_args()
    catalog = Path(os.path.expanduser(args.catalog))
    if not (catalog / "Resources" / "recipe-drafts.json").exists():
        print(f"recipe catalog not found under {catalog}", file=sys.stderr)
        return 1
    recipes = load_recipes(catalog)
    OUT.mkdir(parents=True, exist_ok=True)
    for r in recipes:
        (OUT / f"{r['slug']}.html").write_text(render_recipe(r), encoding="utf-8")
    (OUT / "index.html").write_text(render_index(recipes), encoding="utf-8")
    total = update_sitemap(recipes)
    print(f"Wrote {len(recipes)} recipe pages + recipes/index.html; sitemap has {total} URLs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
