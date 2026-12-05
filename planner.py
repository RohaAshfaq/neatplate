import json, re
import gemini

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _f(x):
    """Price as float. Handles German-style strings like '1,29 €' that Gemini sometimes returns."""
    if isinstance(x, (int, float)):
        return float(x)
    try:
        return float(re.sub(r"[^\d.,-]", "", str(x)).replace(",", "."))
    except ValueError:
        return 0.0


def norm(name):
    """One spelling per pantry item: trimmed, single-spaced, lowercase."""
    return " ".join(str(name).split()).lower()


def pantry_name(name):
    """Pantry spelling: drop shopping-list detail in brackets, so 'Eggs (large, barn)' and 'eggs' are one item."""
    return norm(re.sub(r"\([^)]*\)", " ", str(name)))


def _list(resp, key):
    """Gemini's answer should be {key: [...]}; accept a bare list too. Anything else is a clear error."""
    v = resp if isinstance(resp, list) else resp.get(key) if isinstance(resp, dict) else None
    if not isinstance(v, list):
        raise RuntimeError(f"Gemini's answer had no '{key}' list. Please try again.")
    return v


def _store(p):
    return p["store"].strip() or "a typical Berlin supermarket"


def _prefs_text(p):
    return (f"Shopper lives in Berlin, Germany and buys at {_store(p)} (prices in {p['currency']}, typical current "
            f"shelf prices for that chain). {p['people']} people. Diet: {p['diet']}. "
            f"Avoid/allergies: {p['avoid'] or 'none'}. Max {p['minutes']} min per meal. "
            f"Use metric units and products sold in German supermarkets. Write all text in {p.get('language', 'English')}.")


def _clean_meal(m, day):
    """Fill in anything missing so the UI can always render the meal."""
    ings = [{"name": str(x["name"]), "quantity": x.get("quantity", ""), "unit": str(x.get("unit", ""))}
            for x in (m.get("ingredients") or []) if isinstance(x, dict) and x.get("name")]
    emoji = str(m.get("emoji") or "")
    if not emoji or len(emoji) > 4 or any(c.isalnum() for c in emoji):  # models sometimes put a word here
        emoji = "🍽️"
    return {"day": str(m.get("day") or day), "emoji": emoji,
            "name": str(m.get("name") or "Untitled meal"), "minutes": m.get("minutes", "?"),
            "ingredients": ings, "steps": [str(s) for s in (m.get("steps") or [])],
            "nutrition": _clean_nutrition(m.get("nutrition"))}


NUTRIENTS = ["kcal", "protein_g", "carbs_g", "fat_g", "fiber_g"]


def _clean_nutrition(n):
    """Per-serving estimates as whole numbers; {} if the model left them out."""
    if not isinstance(n, dict):
        return {}
    out = {k: round(_f(n.get(k))) for k in NUTRIENTS if n.get(k) not in (None, "")}
    return out if out.get("kcal") else {}


def _meals_spec(p):
    return ('{"day":"Mon","emoji":"🍝","name":str,"minutes":int,'
            '"ingredients":[{"name":str,"quantity":number,"unit":str}],"steps":[str (max 6)],'
            '"nutrition":{"kcal":int,"protein_g":int,"carbs_g":int,"fat_g":int,"fiber_g":int} '
            '(realistic estimate for ONE serving, from the ingredient amounts)}')


ITEM_SPEC = '{"name":str,"buy":str (e.g. \'1 kg bag\'),"category":str,"price":number}'


def _extra(p, cheaper_by):
    return (f"The last version cost {cheaper_by:.0f} {p['currency']} too much, so use cheaper staples "
            "(beans, lentils, eggs, rice, pasta, frozen veg, seasonal produce) and reuse ingredients across days. "
            if cheaper_by > 0 else "Reuse ingredients across days to avoid waste. ")


BASICS = "oil, salt, pepper, dried herbs and spices, flour, sugar, vinegar, stock cubes"


def pantry_only(p):
    return p.get("mode") == "pantry"


def _mode_rule(p):
    if not pantry_only(p):
        return ""
    return (f"COOK ONLY FROM WHAT I HAVE: every ingredient must come from the pantry list, except basics ({BASICS}), "
            "which you may assume are owned. Do not add anything else. If the pantry can't stretch to a different "
            "dish every day, repeat a dish or plan leftovers rather than adding ingredients. ")


def plan_meals(p, pantry, day=None, avoid_names=(), cheaper_by=0.0):
    """Used by swap: plan dinner(s) without a shopping list."""
    scope = f"ONLY the {day} dinner" if day else f"{len(days(p))} dinners, for {', '.join(days(p))}"
    prompt = f"""You are a budget meal planner. {_prefs_text(p)}
Weekly grocery budget: {p['budget']} {p['currency']}. Pantry on hand: {', '.join(pantry) or 'nothing'}.
Create {scope}. Recipes must be easy, low-effort, with everyday ingredients. {_mode_rule(p)}{_extra(p, cheaper_by)}
Do not use these dishes: {', '.join(avoid_names) or 'none'}.
Quantities are for {p['people']} servings. Return JSON: {{"meals":[{_meals_spec(p)}]}}"""
    meals = [_clean_meal(m, day or DAYS[n % 7])
             for n, m in enumerate(_list(gemini.ask(prompt), "meals")) if isinstance(m, dict)]
    if not meals:
        raise RuntimeError("Gemini didn't return any meals. Please try again.")
    return meals


def _clean_items(raw):
    return [{"name": str(i["name"]), "buy": str(i.get("buy", "")),
             "category": str(i.get("category") or "Other"), "price": _f(i.get("price"))}
            for i in raw if isinstance(i, dict) and i.get("name")]


def shopping_list(p, meals, pantry):
    prompt = f"""{_prefs_text(p)}
Build ONE consolidated grocery list for this week's meals, as bought at {_store(p)}.
Meals: {json.dumps([{'name': m['name'], 'ingredients': m['ingredients']} for m in meals])}
Pantry already owned (do not buy): {', '.join(pantry) or 'nothing'}. Assume salt, pepper and water are owned.
Merge duplicates and round up to realistic pack sizes. Estimate a realistic shelf price in {p['currency']} per item.
Return JSON: {{"items":[{ITEM_SPEC}]}}"""
    return _clean_items(_list(gemini.ask(prompt), "items"))


def days(p):
    return DAYS[:max(1, min(7, int(p.get("dinners", 7))))]


def partial_objects(text, key):
    """The complete {...} objects already streamed inside the "key": [ ... ] array of an unfinished JSON text."""
    i = text.find(f'"{key}"')
    i = text.find("[", i) if i >= 0 else -1
    if i < 0:
        return []
    out, depth, start, in_str, esc = [], 0, None, False, False
    for j in range(i + 1, len(text)):
        c = text[j]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "{":
            if depth == 0:
                start = j
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0 and start is not None:
                try:
                    out.append(json.loads(text[start:j + 1]))
                except json.JSONDecodeError:
                    pass
                start = None
        elif c == "]" and depth == 0:
            break
    return out


def build_week(p, pantry, status=lambda t: None, on_progress=lambda meals, costing: None):
    """Plan the week AND its costed shopping list in one streamed call (half the wait and quota of two calls).
    on_progress(meals_so_far, costing_started) fires as meals arrive, so the UI can fill in cards live.
    If the plan is over budget, asks for a cheaper one, up to 3 tries."""
    d = days(p)
    avoid, over = [], 0.0
    for attempt in range(3):
        status("Planning your week..." if not over else
               f"Over budget by {over:.0f} {p['currency']}, finding cheaper meals (try {attempt + 1} of 3)...")
        prompt = f"""You are a budget meal planner. {_prefs_text(p)}
Weekly grocery budget: {p['budget']} {p['currency']}. Pantry on hand: {', '.join(pantry) or 'nothing'}.
1) Create {len(d)} dinners, one each for {', '.join(d)}. Recipes must be easy, low-effort, with everyday
ingredients. {_mode_rule(p)}{_extra(p, over)}Do not use these dishes: {', '.join(avoid) or 'none'}.
Quantities are for {p['people']} servings.
2) Then build ONE consolidated grocery list for those meals, as bought at {_store(p)}. Leave out pantry items;
assume salt, pepper and water are owned. Merge duplicates and round up to realistic pack sizes. Estimate a
realistic shelf price in {p['currency']} per item.{" In this mode only list basics that are clearly needed and " +
 "not owned; an empty list is fine." if pantry_only(p) else ""}
Return JSON with "meals" FIRST, then "items":
{{"meals":[{_meals_spec(p)}],"items":[{ITEM_SPEC}]}}"""

        def on_text(t):
            got = partial_objects(t, "meals")
            on_progress([_clean_meal(m, d[n % len(d)]) for n, m in enumerate(got) if isinstance(m, dict)],
                        '"items"' in t)

        resp = gemini.ask(prompt, on_text=on_text)
        meals = [_clean_meal(m, d[n % len(d)]) for n, m in enumerate(_list(resp, "meals")) if isinstance(m, dict)]
        if not meals:
            raise RuntimeError("Gemini didn't return any meals. Please try again.")
        raw_items = resp.get("items") if isinstance(resp, dict) else None
        if isinstance(raw_items, list):
            items = _clean_items(raw_items)  # may legitimately be empty in "cook from what I have" mode
        else:  # model skipped the list: fall back to a separate costing call
            status("Costing your grocery list...")
            items = shopping_list(p, meals, pantry)
        total = sum(i["price"] for i in items)
        if total <= p["budget"] or attempt == 2 or pantry_only(p):
            return meals, items
        avoid, over = [m["name"] for m in meals], total - p["budget"]


def swap_meal(p, pantry, meals, idx):
    new = plan_meals(p, pantry, day=meals[idx]["day"], avoid_names=[m["name"] for m in meals])[0]
    meals = meals[:idx] + [new] + meals[idx + 1:]
    return meals, shopping_list(p, meals, pantry)


def scan_photo(jpeg, pantry=()):
    """Fridge/cupboard photo or receipt (English or German) -> dict with
    kind ('photo' | 'receipt'), items (generic English names), and pantry_seen (which of the given pantry items
    are visible). pantry_seen lets the app ask about pantry items that weren't in the photo."""
    have = ", ".join(pantry) or "nothing"
    prompt = f"""This photo is for a pantry app. It shows either food (fridge, cupboard, shelf, groceries on a table)
or a supermarket receipt, which may be in English or German (Lidl, Rewe, Aldi, Edeka, Tesco, ...).
List every edible food or drink item.
For a receipt: read every product line. Receipt lines are often abbreviated, so work out the actual product
(e.g. 'EIER BODENH. 10ST' = eggs, 'TK ERBSEN' = frozen peas, 'H-MILCH 3,5%' = milk, 'HAEHN.BRUSTFIL.' = chicken
breast, 'SEMI SKMD MLK 2PT' = milk). Skip deposits (Pfand), bags (Tragetasche), totals (SUMME), payment, change,
discounts (Rabatt) and non-food items.
For a photo: list the foods you can actually see; don't guess what's inside closed, unlabeled containers.
Write every item in ENGLISH, whatever the language of the receipt or packaging, as a short generic ingredient name
the way a recipe would name it (e.g. 'red lentils', 'chicken breast'): no brands, sizes, quantities or prices.
If no food is visible, return an empty list.
The user's pantry list currently has: {have}.
"pantry_seen": the entries from that pantry list (copied exactly) that you can see in this photo, including ones
you also listed under "items" with a different name. For a receipt, list pantry entries that appear on it.
Return JSON: {{"kind":"photo" or "receipt","items":[str],"pantry_seen":[str]}}"""
    resp = gemini.ask(prompt, jpeg, temperature=0.0)
    items = []
    for x in _list(resp, "items"):
        name = norm(x.get("name", "") if isinstance(x, dict) else x)
        if name and name not in items:
            items.append(name)
    r = resp if isinstance(resp, dict) else {}
    seen = {norm(x) for x in (r.get("pantry_seen") or []) if isinstance(x, str)} & set(pantry)
    return {"kind": "receipt" if r.get("kind") == "receipt" else "photo", "items": items, "pantry_seen": sorted(seen)}


def scan_receipt(jpeg, items):
    """Match a receipt photo against the shopping list. Returns (ids of list items found on the receipt,
    other food bought that wasn't on the list, as English generic names)."""
    listing = "\n".join(f"{n}: {i['name']} ({i.get('buy', '')})" for n, i in enumerate(items))
    prompt = f"""This is a photo of a supermarket receipt (English or German, e.g. Lidl, Rewe, Aldi, Edeka, Tesco).
The shopper was buying from this shopping list (number: item):
{listing}
Read every product line on the receipt. Receipt lines are abbreviated, so work out the actual product
(e.g. 'EIER BODENH. 10ST' = eggs, 'TK ERBSEN' = frozen peas, 'SEMI SKMD MLK' = milk).
1) "matched": the numbers of shopping-list items that appear on the receipt. Match by product, not exact wording
   (e.g. receipt 'ZWIEBELN ROT 1KG' matches list item 'Onions'). Each number at most once.
2) "extra": other edible food or drink on the receipt that matches no list item, as short generic ingredient
   names in ENGLISH (no brands, sizes or prices).
Skip deposits (Pfand), bags, totals, payment, change, discounts and non-food items.
Return JSON: {{"matched":[int],"extra":[str]}}"""
    resp = gemini.ask(prompt, jpeg, temperature=0.0)
    if not isinstance(resp, dict):
        raise RuntimeError("Gemini's answer about the receipt was unreadable. Please try again.")
    ids = []
    for n in resp.get("matched") or []:
        try:
            it = items[int(n)]
        except (ValueError, TypeError, IndexError):
            continue
        if it["id"] not in ids:
            ids.append(it["id"])
    extra = []
    for x in resp.get("extra") or []:
        name = norm(x.get("name", "") if isinstance(x, dict) else x)
        if name and name not in extra:
            extra.append(name)
    return ids, extra
