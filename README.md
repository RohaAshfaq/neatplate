# NeatPlate

A Streamlit app that plans a week of meals around what's already in your kitchen, then builds the grocery list for you. Snap your fridge or a receipt (English or German) and it reads the ingredients for you. Output is always in English.

**Pantry → Meal plan → Groceries**

## Quick start

Requires Python 3.10+ and a free Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey).

```bash
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt

cp .streamlit/secrets.toml.example .streamlit/secrets.toml
# open .streamlit/secrets.toml and paste your key into GEMINI_API_KEY

streamlit run app.py
```

The app opens at http://localhost:8501.

You can also skip the secrets file: set `export GEMINI_API_KEY=...` in your shell, or paste the key into the app when it asks.

## Using it

1. **Pantry**: upload a fridge photo or receipt, or type items in. HEIC photos from an iPhone work too.
2. **Meal plan**: set your preferences (diet, budget, people, store) and generate. Meals appear as they're written. You can swap any meal, or choose to cook only from your pantry.
3. **Groceries**: tick off items as you buy them, or scan your receipt to tick them automatically. Purchases go into your pantry.

## Files

| File | Role |
|---|---|
| `app.py` | UI, pages and per-user storage |
| `planner.py` | Prompts, meal plans, grocery lists, photo/receipt scanning |
| `gemini.py` | Gemini API client with model auto-pick and fallback |
| `.streamlit/config.toml` | Theme |

Your data is saved in `neat_data/<id>.json`. The id is in the URL (`?u=...`), so bookmark it to come back to the same pantry.

## Troubleshooting

- **Quota or "model not found" errors**: the free tier limits some models, and the app falls back to another one automatically. If it keeps failing, wait a few minutes or set `GEMINI_MODEL` in `secrets.toml` to a model listed for your key.
- **Slow generation**: a full week usually takes 30–45 s on the free tier.
- **HEIC photos not loading**: run `pip install pillow-heif`.
