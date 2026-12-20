# Instagram to Tandoor

Share an Instagram post or reel from your iPhone, and the recipe shows up in your Tandoor a few seconds later. Ingredients are split into amount, unit and food, with the steps, servings, times, tags, the post's photo and a link back to the post.

It runs as a Home Assistant app next to your **Tandoor recipes** app. It reaches Tandoor inside Home Assistant at `http://db21ed7f-tandoor-recipes`, and your phone reaches it on port **8765**: at home, or from anywhere through Tailscale.

How it works: the app gets the post's caption and pictures from Instagram. Claude turns them into a structured recipe, and also reads recipes written on the pictures. The app then creates the recipe through Tandoor's API.

## 1. Fill in its settings

On the app's **Configuration** tab:

| Setting | What to enter |
|---|---|
| Tandoor address (inside Home Assistant) | Leave `http://db21ed7f-tandoor-recipes` |
| Tandoor address you open | How you open Tandoor, e.g. `http://homeassistant.local` or `http://<your-ha-tailscale-name>`. Used only for the link after an import. |
| Tandoor API token | In Tandoor: **Settings → API**, create a token with scope `read write` |
| Anthropic API key | console.anthropic.com → API keys. Each import costs roughly 1–3 US cents. |
| Import password | Any long random string. The Shortcut sends it. |

Save, start the app, and turn on **Start on boot** and **Watchdog**. Tap **Open Web UI** to get a small form where you can paste an Instagram link and try it.

## 2. Make the iPhone Shortcut

Use this address in the Shortcut:

- `http://<your-ha-tailscale-name>:8765/import` works anywhere while the Tailscale app is on, on your phone.
- `http://homeassistant.local:8765/import` works only on home Wi-Fi.

Port 8765 isn't on your Tailscale Funnel, so it stays private to your tailnet and home network.

In the Shortcuts app, tap **+**:

1. Tap **ⓘ** → turn on **Show in Share Sheet**. At the top, set it to receive **URLs** and **Text** only.
2. Add **Get Contents of URL**:
   - URL: the address above
   - **Show More** → Method: **POST**
   - Headers: `Authorization` = `Bearer <your import password>`
   - Request Body: **JSON**. Add a **Text** field `url` whose value is the **Shortcut Input** variable.
3. Add **Get Dictionary Value**: value for `message` in **Contents of URL**.
4. Add **If** *Dictionary Value* **has any value**:
   - **Show Notification** with *Dictionary Value*
   - **Otherwise**: **Get Dictionary Value** for `detail` in **Contents of URL**, then **Show Alert** with it
5. Name it "Save to Tandoor".

To use it: in Instagram tap the share (paper plane) button, then **Share to…** → **Save to Tandoor**. It takes 10–40 seconds.

## If Instagram won't give up the caption

Instagram sometimes hides posts from visitors who aren't logged in. The app tries three ways to read a post. If all fail, it says so, and you have two fixes:

- **Paste the caption** into the text box on the app's web form. You can include the link too, so it still takes the photo from the post.
- **Give it Instagram login cookies.** In a desktop browser logged in to Instagram, export cookies for instagram.com in Netscape `cookies.txt` format (for example with the "Get cookies.txt LOCALLY" extension). Save the file as `/share/instagram_cookies.txt` (in Studio Code Server: **Open Folder** → `/share`), then restart the app. A secondary Instagram account is wise for this.

## Updating

New versions show up as an update on the app like any other app. To pick up a newer yt-dlp when Instagram changes something, use **⋮ → Rebuild** on the app page.

## Limits

- Recipes that are only **spoken** in a reel's audio aren't picked up. The app reads the caption and the pictures: the cover image for reels, up to 4 images for carousels.
- Amounts and units are kept as the author wrote them; nothing is converted.
