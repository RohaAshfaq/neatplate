import copy, hashlib, io, json, os, re, uuid
import streamlit as st
from PIL import Image, ImageOps
import gemini, planner

try:  # iPhone photos are HEIC; read them when pillow-heif is installed
    from pillow_heif import register_heif_opener
    register_heif_opener()
    PHOTO_TYPES = ["jpg", "jpeg", "png", "webp", "heic", "heif"]
except ImportError:
    PHOTO_TYPES = ["jpg", "jpeg", "png", "webp"]

st.set_page_config(page_title="NeatPlate", page_icon="🥗", layout="wide")
DATA_DIR = "neat_data"
LEGACY_STATE = "neat_state.json"  # single shared file used before per-user data
DEFAULT = {"prefs": {"store": "Lidl", "currency": "€", "budget": 60.0, "people": 2, "diet": "Anything",
                     "avoid": "", "minutes": 30, "language": "English", "dinners": 7, "mode": "gaps"},
           "pantry": [], "meals": [], "items": [], "bought": [], "spent": 0.0}
S = st.session_state

# ---------- Per-user data ----------
# Each browser gets a private random id in the URL (?u=...). Data lives in neat_data/<id>.json, so users of a
# deployed app never see each other's pantry. Bookmark the link to keep your data.
uid = st.query_params.get("u", "")
if not re.fullmatch(r"[0-9a-f]{16}", uid):
    uid = S.get("uid") or uuid.uuid4().hex[:16]
    st.query_params["u"] = uid
S.uid = uid
STATE = os.path.join(DATA_DIR, f"{uid}.json")


def load():
    os.makedirs(DATA_DIR, exist_ok=True)
    if not os.path.exists(STATE) and os.path.exists(LEGACY_STATE):
        os.replace(LEGACY_STATE, STATE)  # one-time: the first visitor (you, locally) keeps the old data
    try:
        with open(STATE) as f:
            d = json.load(f)
        if not isinstance(d, dict):
            raise ValueError("not a JSON object")
        return d
    except FileNotFoundError:
        return copy.deepcopy(DEFAULT)
    except Exception:
        os.replace(STATE, STATE + ".broken")
        S.load_warning = "Your saved data couldn't be read, so NeatPlate started fresh (old file kept as .broken)."
        return copy.deepcopy(DEFAULT)


if S.get("data_uid") != uid:
    S.data, S.data_uid = load(), uid
D = S.data
for k, v in DEFAULT.items():
    D.setdefault(k, copy.deepcopy(v))
for k, v in DEFAULT["prefs"].items():
    D["prefs"].setdefault(k, v)
D["pantry"] = sorted({planner.pantry_name(x) for x in D["pantry"] if planner.pantry_name(x)})
if D.get("plan_inputs"):  # same spelling in the plan's snapshot, so the clean-up doesn't look like a change
    D["plan_inputs"]["pantry"] = sorted({planner.pantry_name(x) for x in D["plan_inputs"]["pantry"]} - {""})


def set_items(items, keep_ticks=False):
    """Give every grocery item a fresh unique id. Checkbox keys and 'bought' use ids, not names, so
    duplicate names can't collide and a brand-new plan never inherits old ticks. keep_ticks (used by swap)
    re-ticks items that were already ticked under the same name."""
    ticked = {planner.norm(i["name"]) for i in D["items"] if i.get("id") in D["bought"]} if keep_ticks else set()
    for it in items:
        it["id"] = uuid.uuid4().hex[:10]
    D["items"], D["bought"] = items, [i["id"] for i in items if planner.norm(i["name"]) in ticked]


# Migrate state saved before items had ids ('bought' held names then).
if any("id" not in it for it in D["items"]):
    names = set(D["bought"])
    set_items(D["items"])
    D["bought"] = [it["id"] for it in D["items"] if it["name"] in names]


def save():
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(D, f, indent=2)
    os.replace(tmp, STATE)  # atomic: a crash mid-write can't leave a half-written file


def add_to_pantry(names):
    D["pantry"] = sorted(set(D["pantry"]) | {planner.pantry_name(x) for x in names if planner.pantry_name(x)})


def run(label, fn):
    try:
        with st.spinner(label):
            return fn()
    except Exception as e:
        st.error(str(e))


def in_pantry(ingredient):
    """Loose match so 'red lentils' in the pantry counts for 'Red lentils (dried)' in a recipe."""
    n = planner.norm(ingredient)
    return any(x == n or (len(x) >= 3 and (x in n or n in x)) for x in D["pantry"])


p = D["prefs"]
# Sidebar sections, in the order a week naturally goes: what I have -> what I want -> what to cook -> what to buy.
PAGES = [("Pantry", ":material/kitchen:"), ("Preferences", ":material/tune:"),
         ("Meal plan", ":material/restaurant_menu:"), ("Groceries", ":material/shopping_cart:")]
PANTRY, PREFS, PLAN, SHOP = range(4)
DAY_NAMES = {"Mon": "Monday", "Tue": "Tuesday", "Wed": "Wednesday", "Thu": "Thursday", "Fri": "Friday",
             "Sat": "Saturday", "Sun": "Sunday"}
if not isinstance(S.get("page"), int):  # new users start with their pantry; returning users land on their plan
    S.page = PLAN if D["meals"] else PANTRY


def goto(i, autogen=False):
    S.page = i
    if autogen:
        S.autogen = True


def plan_inputs():
    """What a plan depends on. Saved with each plan so we can tell when it's out of date."""
    return {"prefs": dict(p), "pantry": sorted(D["pantry"])}


LABELS = {"store": "store", "budget": "budget", "people": "people", "dinners": "dinners", "minutes": "max minutes",
          "diet": "diet", "avoid": "allergies", "language": "language", "currency": "currency",
          "mode": "plan mode"}


def plan_changes():
    """Human-readable list of what changed since the current plan was made ([] = up to date)."""
    if not D["meals"]:
        return []
    snap = D.get("plan_inputs")
    if not snap:
        return ["made before your current pantry and settings"]
    out = []
    added = set(D["pantry"]) - set(snap["pantry"])
    gone = set(snap["pantry"]) - set(D["pantry"])
    if added or gone:
        out.append("pantry: " + ", ".join(x for x in [f"+{len(added)} items" if added else "",
                                                     f"-{len(gone)} items" if gone else ""] if x))
    for k, label in LABELS.items():
        old, new = snap["prefs"].get(k, DEFAULT["prefs"].get(k)), p.get(k)  # settings added later = default
        if old != new:
            out.append(f"{label} {old or '-'} → {new or '-'}")
    return out


def page_title(title, subtitle):
    st.markdown(f"# {title}")
    st.caption(subtitle)


def cta(label, to, autogen=False, help=None, icon=":material/arrow_forward:"):
    """The one obvious next action at the bottom of a page."""
    st.write("")
    _, r = st.columns([3, 2])
    r.button(label, on_click=goto, args=(to, autogen), type="primary", use_container_width=True, icon=icon,
             help=help, key=f"cta_{to}_{autogen}")


def budget_card():
    """Plan cost = already bought (moved to pantry) + still on the list, so it doesn't shrink as you shop."""
    total = D["spent"] + sum(i["price"] for i in D["items"])
    left = p["budget"] - total
    c = p["currency"]
    with st.container(border=True):  # one compact line: reads well on a phone too
        st.markdown(f"### {c}{total:.2f} <span style='font-size:1rem;font-weight:400;opacity:.7'>"
                    f"estimated, of {c}{p['budget']:.0f} budget</span>", unsafe_allow_html=True)
        st.progress(min(total / p["budget"], 1.0) if p["budget"] else 0.0)
        st.markdown(f":green[**{c}{left:.2f} left**]" if left >= 0 else f":red[**{c}{-left:.2f} over budget**]")
    if left < 0:
        st.warning(f"This plan is about {p['currency']}{-left:.2f} over your budget. NeatPlate tried 3 times to "
                   "bring it down. Swap the priciest meals, add what you already have to your Pantry, or raise "
                   "the budget in Preferences, then make a new plan.")


def status(i):
    """Short live status shown under each sidebar item."""
    if i == PANTRY:
        return f"{len(D['pantry'])} items" if D["pantry"] else "Empty"
    if i == PREFS:
        return (f"{p['dinners']} dinners · from pantry" if planner.pantry_only(p)
                else f"{p['dinners']} dinners · {p['currency']}{p['budget']:.0f}")
    if i == PLAN:
        return "Not planned yet" if not D["meals"] else "Needs update" if plan_changes() else "Up to date"
    if not D["meals"]:
        return "No plan yet"
    return f"{len(D['items'])} to buy" if D["items"] else "All done"


def photo_jpeg(data):
    """Phone photo -> upright JPEG that keeps small receipt text legible."""
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")  # phones store photos sideways
    img.thumbnail((3072, 3072))
    buf = io.BytesIO(); img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def photo_input(label, key):
    """Upload or camera, user's choice. Returns (bytes, md5) or (None, None)."""
    how = st.radio("Photo source", ["⬆ Upload a photo", "📷 Take a photo"], horizontal=True,
                   label_visibility="collapsed", key=f"{key}_how")
    photo = (st.file_uploader(label, type=PHOTO_TYPES, key=f"{key}_up") if how.startswith("⬆")
             else st.camera_input(label, key=f"{key}_cam"))
    if photo is None:
        return None, None
    data = photo.getvalue()
    return data, hashlib.md5(data).hexdigest()


def move_to_pantry(ids, extra=()):
    """Shopping done: bought list items (and any extras) go into the pantry. Neither makes the plan stale."""
    got = [i for i in D["items"] if i["id"] in ids]
    names = {planner.pantry_name(i["name"]) for i in got} | {planner.pantry_name(x) for x in extra}
    add_to_pantry(names)
    if D.get("plan_inputs"):
        D["plan_inputs"]["pantry"] = sorted(set(D["plan_inputs"]["pantry"]) | names)
    D["spent"] += sum(i["price"] for i in got)
    D["items"] = [i for i in D["items"] if i["id"] not in ids]
    D["bought"] = []


def prefs_form(t):
    """All preferences, grouped. Edits dict t in place: the live prefs on the Preferences page, or a draft
    in the Edit dialog (so closing the dialog discards changes)."""
    with st.container(border=True):
        st.markdown("**🛒 Shopping**")
        modes = {"gaps": "Use my pantry, buy what's missing", "pantry": "Cook only from what I have"}
        t["mode"] = st.radio("How should NeatPlate plan?", list(modes), format_func=modes.get, horizontal=True,
                             index=list(modes).index(t.get("mode", "gaps")))
        if t["mode"] == "pantry":
            st.caption(f"No shopping: every meal uses your pantry ({len(D['pantry'])} items) plus basics like "
                       "oil, salt and spices. Dishes may repeat if the pantry is small.")
        stores = ["Lidl", "Rewe", "Aldi Nord", "Edeka", "Penny", "Netto", "Kaufland", "Other"]
        c1, c2, c3 = st.columns([2, 2, 1])
        sel = c1.selectbox("Store", stores, stores.index(t["store"]) if t["store"] in stores else len(stores) - 1)
        if sel == "Other":
            t["store"] = c1.text_input("Store name", "" if t["store"] in stores else t["store"]).strip()
            if not t["store"]:
                c1.caption("No store named, so prices will be for a typical Berlin supermarket.")
        else:
            t["store"] = sel
        t["budget"] = c2.number_input("Weekly budget", 5.0, 2000.0, float(t["budget"]), 5.0)
        t["currency"] = c3.text_input("Currency", t["currency"])
    with st.container(border=True):
        st.markdown("**🏠 Household**")
        c1, c2, c3 = st.columns(3)
        t["people"] = c1.number_input("People", 1, 12, int(t["people"]))
        t["dinners"] = c2.slider("Dinners per week", 3, 7, int(t["dinners"]), help="Fewer dinners = faster plans.")
        t["minutes"] = c3.slider("Max cooking minutes", 10, 120, int(t["minutes"]), 5)
    with st.container(border=True):
        st.markdown("**🥦 Food**")
        diets = ["Anything", "Vegetarian", "Vegan", "Pescatarian", "Halal", "Gluten-free", "High-protein"]
        langs = ["English", "Deutsch"]
        c1, c2 = st.columns(2)
        t["diet"] = c1.selectbox("Diet", diets, diets.index(t["diet"]) if t["diet"] in diets else 0)
        t["language"] = c2.selectbox("Recipe language", langs,
                                     langs.index(t["language"]) if t["language"] in langs else 0)
        t["avoid"] = st.text_input("Allergies / dislikes", t["avoid"], placeholder="e.g. peanuts, mushrooms")


MODE_CHIP = {"gaps": "🛒 Buy what's missing", "pantry": "🧊 Cook from pantry only"}


def prefs_chips(t):
    """Current preferences as a row of chips."""
    chips = [f":gray-badge[🏪 {t['store'] or 'Any store'}]"]
    if not planner.pantry_only(t):
        chips.append(f":gray-badge[💶 {t['currency']}{float(t['budget']):.0f} budget]")
    chips += [f":gray-badge[👥 {t['people']} {'person' if int(t['people']) == 1 else 'people'}]",
              f":gray-badge[🍽 {t['dinners']} dinners]", f":gray-badge[⏱ ≤ {t['minutes']} min]",
              f":gray-badge[🥗 {t['diet']}]"]
    if t.get("avoid"):
        chips.append(f":red-badge[🚫 {t['avoid']}]")
    if t.get("language", "English") != "English":
        chips.append(f":gray-badge[🌐 {t['language']}]")
    chips.append(f":green-badge[{MODE_CHIP.get(t.get('mode', 'gaps'))}]")
    return " ".join(chips)


@st.dialog("Edit preferences", width="large")
def edit_prefs():
    prefs_form(S.pref_draft)
    st.write("")
    c1, c2 = st.columns(2)
    if D["meals"]:
        save_only = c1.button("Save", use_container_width=True)
        regen = c2.button("Save & update plan", type="primary", use_container_width=True,
                          icon=":material/auto_awesome:")
    else:
        save_only = c2.button("Save", type="primary", use_container_width=True)
        regen = False
    if save_only or regen:
        p.update(S.pref_draft)
        if regen:
            S.autogen = True
        save(); st.rerun()  # closes the dialog


def open_prefs_dialog(key):
    if st.button("Edit", icon=":material/edit:", type="tertiary", key=key, help="Change your preferences"):
        S.pref_draft = dict(p)  # edit a copy: closing the dialog discards changes
        edit_prefs()


# ---------- Look ----------
# Colours, fonts and corners come from .streamlit/config.toml. This only left-aligns the sidebar menu items
# and tightens the menu spacing; everything still works if Streamlit changes these class names.
st.markdown("""<style>
section[data-testid="stSidebar"] .stButton button { justify-content: flex-start; padding-left: .9rem; }
section[data-testid="stSidebar"] .stButton button div { justify-content: flex-start; }
section[data-testid="stSidebar"] [data-testid="stVerticalBlock"] { gap: .35rem; }
</style>""", unsafe_allow_html=True)

if S.get("load_warning"):
    st.warning(S.pop("load_warning"))
page = S.page

# ---------- Pantry ----------
if page == PANTRY:
    page_title("Pantry", "What's in your kitchen right now? NeatPlate plans around it and won't make you buy it again.")
    left, right = st.columns([3, 2], gap="large")
    with left.container(border=True):
        st.markdown("**📸 Scan your fridge or cupboard**")
        st.caption("One photo per shelf works best. Already shopped? A receipt works too.")
        data, h = photo_input("Fridge or cupboard photo", "kitchen")
        if data is not None and S.get("scanned") != h:  # scan each new photo once, automatically
            found = run("Reading your photo…", lambda: planner.scan_photo(photo_jpeg(data), D["pantry"]))
            if found is not None:
                S.scanned, S.found = h, found
    with right.container(border=True):
        st.markdown("**✍️ Add by hand**")
        with st.form("add", clear_on_submit=True, border=False):
            new = st.text_input("Items", placeholder="rice, olive oil, onions", label_visibility="collapsed")
            if st.form_submit_button("Add to pantry", use_container_width=True, icon=":material/add:") and new:
                add_to_pantry(new.split(","))
                save(); st.rerun()

    found = S.get("found")
    if isinstance(found, list):  # result saved by an older version of the app in this session
        found = {"kind": "receipt", "items": found, "pantry_seen": []}
    if found is not None:
        items = found["items"]
        new = [x for x in items if not in_pantry(x)]
        already = [x for x in items if in_pantry(x)]
        # A pantry item counts as seen if Gemini said so, or if a detected item is clearly the same thing.
        seen = set(found["pantry_seen"]) | {x for x in D["pantry"]
                                            if any(f == x or (len(x) >= 3 and (x in f or f in x)) for f in items)}
        missing = [x for x in D["pantry"] if x not in seen] if found["kind"] == "photo" and items else []
        if not items:
            st.info("No food found in this photo. Try a sharper, closer shot.")
            if st.button("OK", key="found_ok"):
                S.found = None; st.rerun()
        else:
            with st.container(border=True):
                what = "receipt" if found["kind"] == "receipt" else "photo"
                st.markdown(f"### Found {len(items)} item{'s' if len(items) != 1 else ''} in your {what}")
                add = []
                if new:
                    st.markdown(f"**New ({len(new)})**: untick anything that's wrong")
                    cols = st.columns(3)
                    add = [x for n, x in enumerate(new)
                           if cols[n % 3].checkbox(x, value=True, key=f"f_{S.scanned}_{n}")]
                if already:
                    st.caption("✓ Already in your pantry: " + ", ".join(already))
                drop = []
                if missing:
                    with st.expander(f"🤔 {len(missing)} pantry items weren't in this photo. Used any up?"):
                        keys = [f"m_{S.scanned}_{n}" for n in range(len(missing))]
                        for k in keys:  # state set in one place only, so "Select all" can drive it too
                            S.setdefault(k, False)
                        all_on = all(S[k] for k in keys)

                        def select_all(value):
                            """Callback: runs before the checkboxes are drawn, so it may set their state."""
                            for k in keys:
                                S[k] = value

                        t1, t2 = st.columns([3, 1], vertical_alignment="center")
                        t1.caption("Tick the ones that are gone. Only do this if the photo shows the whole "
                                   "fridge or cupboard where they'd normally be.")
                        t2.button("Deselect all" if all_on else "Select all", type="tertiary",
                                  use_container_width=True, key=f"m_all_{S.scanned}",
                                  icon=":material/remove_done:" if all_on else ":material/done_all:",
                                  on_click=select_all, args=(not all_on,))
                        cols = st.columns(3)
                        drop = [x for n, x in enumerate(missing) if cols[n % 3].checkbox(x, key=keys[n])]
                change = " · ".join(x for x in [f"+{len(add)} new" if add else "",
                                                 f"−{len(drop)} used up" if drop else ""] if x)
                c1, c2, _ = st.columns([2, 1, 1])
                if c1.button(f"Update pantry ({change})" if change else "Nothing to change", type="primary",
                             disabled=not change, icon=":material/check:", use_container_width=True):
                    add_to_pantry(add)
                    D["pantry"] = [x for x in D["pantry"] if x not in drop]
                    S.found = None; S.pills_ver = S.get("pills_ver", 0) + 1
                    save(); st.rerun()
                if c2.button("Discard", use_container_width=True):
                    S.found = None; st.rerun()

    st.write("")
    h1, h2 = st.columns([3, 1], vertical_alignment="bottom")
    h1.markdown(f"### In your kitchen · {len(D['pantry'])}")
    if D["pantry"] and not S.get("confirm_clear"):
        if h2.button("Clear pantry", type="tertiary", icon=":material/delete_sweep:", use_container_width=True):
            S.confirm_clear = True; st.rerun()
    if S.get("confirm_clear"):
        with st.container(border=True):
            st.markdown(f"**Remove all {len(D['pantry'])} items and start fresh?** This can't be undone.")
            c1, c2, _ = st.columns([1, 1, 2])
            if c1.button("Yes, clear it", type="primary", use_container_width=True):
                D["pantry"] = []; S.confirm_clear = False; S.found = None
                save(); st.rerun()
            if c2.button("Cancel", key="clear_cancel", use_container_width=True):
                S.confirm_clear = False; st.rerun()
    if not D["pantry"]:
        st.caption("Nothing yet. Scan a photo or add items above, or skip this if you're starting from scratch.")
    else:
        st.caption("Tap items to select them for removal.")
        ver = S.get("pills_ver", 0)
        picked = st.pills("Pantry items", D["pantry"], selection_mode="multi", key=f"pills_{ver}",
                          label_visibility="collapsed")
        if picked and st.button(f"Remove {len(picked)} selected", icon=":material/delete:"):
            D["pantry"] = [x for x in D["pantry"] if x not in picked]
            S.pills_ver = ver + 1
            save(); st.rerun()
    cta("Continue to meal plan", PLAN)

# ---------- Preferences ----------
elif page == PREFS:
    page_title("Preferences", "How you shop and eat. You can also change these from the Meal plan.")
    prefs_form(p)
    if not D["meals"]:
        cta("Generate my plan", PLAN, autogen=True, icon=":material/auto_awesome:")
    elif plan_changes():
        cta("Update my plan", PLAN, autogen=True, icon=":material/auto_awesome:",
            help="You changed your pantry or preferences since this plan was made.")
    else:
        cta("See my plan", PLAN)

# ---------- Meal plan ----------
elif page == PLAN:
    page_title("Meal plan", f"{p['dinners']} easy dinners for {p['people']}"
               + (", cooked from what you have." if planner.pantry_only(p)
                  else f", costed at {p['store'] or 'your store'}."))
    want = None
    auto = S.pop("autogen", False)  # "Save & update plan" in the Edit dialog, or Update on the Preferences page
    stale = plan_changes()

    def week_card():
        """Your current preferences at a glance, with Edit. Returns True if the user asked for a (new) plan."""
        go = False
        with st.container(border=True):
            h1, h2 = st.columns([5, 1], vertical_alignment="center")
            h1.markdown("**Your week**")
            with h2:
                open_prefs_dialog("edit_prefs")
            st.markdown(prefs_chips(p))
            st.caption(f"🧺 Planning around {len(D['pantry'])} pantry item{'s' if len(D['pantry']) != 1 else ''}.")
            if not D["meals"]:
                go = st.button("Generate my week", type="primary", icon=":material/auto_awesome:")
            elif stale:
                st.markdown(":orange[**Changed since this plan was made:**] " + " · ".join(stale))
                go = st.button("Update plan with these changes", type="primary", icon=":material/auto_awesome:")
            elif S.get("confirm_new"):
                st.markdown("**Replace this plan?** Your current meals and grocery list will be replaced.")
                c1, c2, _ = st.columns([1, 1, 2])
                if c1.button("Yes, make a new plan", type="primary", use_container_width=True):
                    S.confirm_new = False; go = True
                if c2.button("Cancel", use_container_width=True):
                    S.confirm_new = False; st.rerun()
            elif st.button("Make a new plan", type="tertiary", icon=":material/refresh:"):
                S.confirm_new = True; st.rerun()
        return go

    if planner.pantry_only(p) and not D["pantry"]:
        with st.container(border=True):
            st.markdown("**Your pantry is empty**, so there's nothing to cook from yet. Add what you have, or let "
                        "NeatPlate buy what's missing.")
            c1, c2 = st.columns(2)
            c1.button("Add what I have", on_click=goto, args=(PANTRY,), type="primary", use_container_width=True,
                      icon=":material/photo_camera:")
            if c2.button("Buy what's missing instead", use_container_width=True):
                p["mode"] = "gaps"; st.rerun()
    elif not D["meals"] and not D["pantry"] and not S.get("from_scratch"):
        with st.container(border=True):
            st.markdown("**Your pantry is empty.** If you have food at home, add it first so NeatPlate "
                        "plans around it and leaves it off your shopping list.")
            c1, c2 = st.columns(2)
            c1.button("Add what I have", on_click=goto, args=(PANTRY,), type="primary",
                      use_container_width=True, icon=":material/photo_camera:")
            if c2.button("I'm starting from scratch, plan anyway", use_container_width=True):
                S.from_scratch = True; want = "go"
    else:
        if week_card() or auto:
            want = "go"

    if D["meals"] and want is None:
        budget_card()
        nut = [m["nutrition"] for m in D["meals"] if m.get("nutrition")]
        if nut:
            avg = {k: round(sum(n.get(k, 0) for n in nut) / len(nut)) for k in planner.NUTRIENTS}
            st.markdown(f"**Average dinner, per serving:** :orange-badge[🔥 {avg['kcal']} kcal] "
                        f":blue-badge[💪 {avg['protein_g']} g protein] :gray-badge[🍞 {avg['carbs_g']} g carbs] "
                        f":gray-badge[🧈 {avg['fat_g']} g fat] :gray-badge[🌾 {avg['fiber_g']} g fiber]")
            st.caption("Nutrition values are AI estimates from the recipe amounts, not lab values.")
        elif not stale:
            st.caption("This plan was made before nutrition values were added. Make a new plan to see them.")

    if want == "go":
        box = st.empty()
        week = planner.days(p)
        slots = [c.empty() for r in range(0, len(week), 2) for c in st.columns(2)][:len(week)]
        shown = {"n": -1, "costing": False}

        def progress(meals, costing):
            """Skeleton cards up front; each fills in as soon as its meal has streamed in."""
            if len(meals) != shown["n"]:
                shown["n"] = len(meals)
                for i, slot in enumerate(slots):
                    card = slot.container(border=True)
                    if i < len(meals):
                        m = meals[i]
                        card.caption(DAY_NAMES.get(m["day"], m["day"]).upper())
                        card.markdown(f"### {m['emoji']} {m['name']}")
                        card.markdown(f":gray-badge[⏱ {m['minutes']} min] "
                                      f":gray-badge[🧺 {len(m['ingredients'])} ingredients]")
                    else:
                        card.caption(DAY_NAMES.get(week[i], week[i]).upper())
                        card.markdown("### ⏳ Planning…")
                        card.markdown(":gray-badge[ ] :gray-badge[ ]")
            if costing and not shown["costing"]:
                shown["costing"] = True
                box.info("All meals planned. Pricing your grocery list…")

        def on_status(t):
            shown["n"], shown["costing"] = -1, False  # a new attempt streams from scratch
            box.info(t)
            progress([], False)

        res = run("Working…", lambda: planner.build_week(p, D["pantry"], on_status, progress))
        box.empty()
        if res:
            D["meals"], items = res
            set_items(items)
            D["spent"] = 0.0
            D["plan_inputs"] = plan_inputs()
            save(); st.rerun()

    # Row by row (not column by column) so the days stay in order when columns stack on a phone.
    cells = [c for r in range(0, len(D["meals"]), 2) for c in st.columns(2)]
    for i, m in enumerate(D["meals"]):
        with cells[i].container(border=True):
            st.caption(DAY_NAMES.get(m.get("day", ""), m.get("day", "")).upper())
            st.markdown(f"### {m.get('emoji', '🍽️')} {m.get('name', '')}")
            ings = m.get("ingredients", [])
            have = [x.get("name", "") for x in ings if in_pantry(x.get("name", ""))]
            n = m.get("nutrition") or {}
            st.markdown(f":gray-badge[⏱ {m.get('minutes', '?')} min] :gray-badge[🧺 {len(ings)} ingredients]"
                        + (f" :green-badge[✓ {len(have)} from your pantry]" if have else "")
                        + (f"  \n:orange-badge[🔥 {n['kcal']} kcal] :blue-badge[P {n.get('protein_g', '?')} g] "
                           f":gray-badge[C {n.get('carbs_g', '?')} g] :gray-badge[F {n.get('fat_g', '?')} g]"
                           if n else ""))
            with st.expander("Recipe & nutrition"):
                if n:
                    cols = st.columns(5)
                    for c, (k, label) in zip(cols, [("kcal", "Calories"), ("protein_g", "Protein"),
                                                    ("carbs_g", "Carbs"), ("fat_g", "Fat"), ("fiber_g", "Fiber")]):
                        c.metric(label, f"{n.get(k, '–')}{'' if k == 'kcal' else ' g'}")
                    st.caption("Per serving · AI estimate")
                st.markdown("\n".join(
                    f"- {x.get('quantity', '')} {x.get('unit', '')} {x.get('name', '')}"
                    + (" :green[✓ have it]" if in_pantry(x.get("name", "")) else "")
                    for x in ings))
                st.markdown("\n".join(f"{j + 1}. {s}" for j, s in enumerate(m.get("steps", []))))
            if st.button("Swap", key=f"sw{i}", type="tertiary", icon=":material/autorenew:",
                         help="Replace this dinner with a different one"):
                res = run("Finding another meal…", lambda: planner.swap_meal(p, D["pantry"], D["meals"], i))
                if res:  # new list already excludes pantry items, so D["spent"] stays valid
                    D["meals"], items = res
                    set_items(items, keep_ticks=True)
                    save(); st.rerun()
    if D["meals"]:
        st.write("")
        _, r = st.columns([3, 2])
        r.button("Go to groceries", on_click=goto, args=(SHOP,), type="primary", use_container_width=True,
                 icon=":material/shopping_cart:")

# ---------- Groceries ----------
else:
    page_title("Groceries", f"Everything you still need from {p['store'] or 'your store'}, grouped by aisle.")
    if not D["meals"]:
        st.info("No plan yet, so there's nothing to buy.")
        st.button("Make a plan", on_click=goto, args=(PLAN,), type="primary", icon=":material/restaurant_menu:")
    else:
        budget_card()
        if not D["items"]:
            st.success("Nothing left to buy. Enjoy your week! 🎉" if D["spent"] or not planner.pantry_only(p)
                       else "Nothing to buy: this plan only uses what you have. 🎉")
        else:
            with st.expander("🧾 Back from the shop? Scan your receipt instead of ticking",
                             expanded=S.get("receipt") is not None):
                st.caption("NeatPlate ticks off what's on the receipt and adds anything extra you bought "
                           "to your pantry. English or German receipts.")
                data, h = photo_input("Receipt photo", "receipt")
                if data is not None and S.get("receipt_scanned") != h:
                    res = run("Reading your receipt…", lambda: planner.scan_receipt(photo_jpeg(data), D["items"]))
                    if res is not None:
                        S.receipt_scanned, S.receipt = h, res
                if S.get("receipt") is not None:
                    ids, extra = S.receipt
                    by_id = {i["id"]: i for i in D["items"]}
                    ids = [x for x in ids if x in by_id]
                    if not ids and not extra:
                        st.info("Couldn't find any food on this receipt. Try a flatter, closer photo.")
                    else:
                        st.markdown(f"**On your list, found on the receipt ({len(ids)}):**")
                        keep = [x for x in ids
                                if st.checkbox(by_id[x]["name"], True, key=f"r_{S.receipt_scanned}_{x}")]
                        keep_extra = []
                        if extra:
                            st.markdown(f"**Also bought, not on the list ({len(extra)}):**")
                            keep_extra = [x for n, x in enumerate(extra)
                                          if st.checkbox(x, True, key=f"rx_{S.receipt_scanned}_{n}")]
                        missing = [i["name"] for i in D["items"] if i["id"] not in ids]
                        if missing:
                            st.caption("Not on the receipt, still to buy: " + ", ".join(missing))
                        c1, c2 = st.columns(2)
                        if c1.button(f"Move {len(keep) + len(keep_extra)} items to pantry", type="primary",
                                     disabled=not (keep or keep_extra), use_container_width=True,
                                     icon=":material/check:"):
                            move_to_pantry(keep, keep_extra); S.receipt = None
                            save(); st.rerun()
                        if c2.button("Discard", key="receipt_discard", use_container_width=True):
                            S.receipt = None; st.rerun()

            total_n = len(D["items"])
            in_basket = sum(bool(S.get(f"b_{i['id']}", i["id"] in D["bought"])) for i in D["items"])
            h1, h2 = st.columns([3, 1], vertical_alignment="bottom")
            h1.markdown(f"**Or tick items as you shop** · {in_basket} of {total_n} in your basket")
            all_in = in_basket == total_n

            def tick_all(value):
                """Callback: runs before the checkboxes are drawn, so it may set their state."""
                for i in D["items"]:
                    S[f"b_{i['id']}"] = value
                D["bought"] = [i["id"] for i in D["items"]] if value else []

            h2.button("Untick all" if all_in else "Tick all", type="tertiary", use_container_width=True,
                      icon=":material/remove_done:" if all_in else ":material/done_all:",
                      on_click=tick_all, args=(not all_in,))
            st.progress(in_basket / total_n)
            cats = {}
            for it in D["items"]:
                cats.setdefault(it.get("category", "Other"), []).append(it)
            for cat, its in cats.items():
                with st.container(border=True):
                    st.markdown(f"**{cat}** :gray[· {len(its)}]")
                    for it in its:
                        key = f"b_{it['id']}"
                        if key not in S:  # state set in one place only, so "Tick all" can drive it too
                            S[key] = it["id"] in D["bought"]
                        done = st.checkbox(f"{it['name']} :gray[{it.get('buy', '')} · "
                                           f"{p['currency']}{it['price']:.2f}]", key=key)
                        if done and it["id"] not in D["bought"]:
                            D["bought"].append(it["id"])
                        if not done and it["id"] in D["bought"]:
                            D["bought"].remove(it["id"])
            c1, c2 = st.columns(2)
            if c1.button(f"Bought {len(D['bought'])} items: move to pantry", type="primary",
                         disabled=not D["bought"], use_container_width=True, icon=":material/check:"):
                move_to_pantry(list(D["bought"]))
                save(); st.rerun()
            txt = "\n".join(f"[ ] {i['name']} ({i.get('buy', '')})" for i in D["items"])
            c2.download_button("Download list", txt, "grocery_list.txt", use_container_width=True,
                               icon=":material/download:")

# ---------- Sidebar: brand, menu, key ----------
# Drawn last so the status lines reflect any change made on the page in this same run.
with st.sidebar:
    st.markdown("## 🥗 NeatPlate")
    st.caption("Budget dinners for Berlin shoppers")
    st.write("")
    def menu_item(i):
        label, icon = PAGES[i]
        here = S.page == i
        st.button(f"**{label}** · {status(i)}" if here else f"{label} :gray[· {status(i)}]", icon=icon,
                  type="primary" if here else "tertiary", use_container_width=True, on_click=goto, args=(i,),
                  key=f"menu_{i}")

    for i in (PANTRY, PLAN, SHOP):  # the weekly flow
        menu_item(i)
    st.divider()
    menu_item(PREFS)  # settings, not a step
    if not gemini.api_key():
        S.api_key = st.text_input("Google AI Studio key", type="password",
                                  help="Kept in this browser session only. Free key: aistudio.google.com/apikey")
    else:
        st.caption("🔑 Gemini key connected")
    st.caption("🔖 Your data is tied to this page's link. Bookmark it to come back to your plan and pantry.")

save()
