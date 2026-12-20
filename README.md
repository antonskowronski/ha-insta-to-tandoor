# Instagram to Tandoor: a Home Assistant app

Share an Instagram recipe post or reel from your iPhone, and it's saved in [Tandoor](https://github.com/TandoorRecipes/recipes) with ingredients, steps, servings, times, tags, the photo and a link back to the post. Claude reads the caption and the pictures and turns them into a structured recipe.

Made to run next to the **Tandoor recipes** app from [alexbelgium/hassio-addons](https://github.com/alexbelgium/hassio-addons).

## Install

1. In Home Assistant: **Settings → Apps → App store → ⋮ → Repositories**, add `https://github.com/antonskowronski/ha-insta-to-tandoor`, and close the dialog.
2. Find **Instagram to Tandoor** in the store and install it.
3. Follow the app's **Documentation** tab to fill in its settings and set up the iPhone Shortcut.

You need a Tandoor API token and an Anthropic API key. Each import costs roughly 1–3 US cents in API use.
