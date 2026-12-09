# Your own Google Cloud project (optional, ~15 minutes, free)

> **You don't need this to use Fealty.** By default Fealty connects through its shared Google project:
> just press **Connect with Google** on the Setup page. Your own project gives you your own daily quota
> (10,000 units instead of a share), whole channel catalogs, and no dependence on Fealty's project. On
> the Setup page, open **Advanced: use your own Google project**.

Fealty reads your YouTube subscriptions through **your own** Google Cloud project: a free account
area where Google lets you create an "OAuth client" (the thing that lets an app ask for your
permission). **Do not add a billing account**: without one, Google cannot charge anything.

> **It's free: Google never needs a card for this.** If Google asks for a payment, a billing account
> or a "free trial" (the Google Cloud home page pushes it), you are in the wrong place: close it and
> open https://console.cloud.google.com directly.

How it works: Fealty's **Setup page** has these same steps with direct links and **Copy** buttons.
You click through steps 1 to 4 in Google Cloud, then paste two values into
Fealty's **Setup page** (step 5). The Setup page saves them, checks each step and tells you what
to fix. You don't need to edit any file.

Menu names may differ slightly; Google renames things from time to time.

## 1. Create the project

1. Open https://console.cloud.google.com and sign in with the Google account you use on YouTube.
   Accept the terms if asked.
2. Top bar → project selector (next to the Google Cloud logo) → **New project**.
   - Project name: `fealty`.
   - Organisation / location: leave **No organisation**.
   - **Create**.
3. Wait a few seconds, then open the project selector again and **select `fealty`**. Every step
   below happens inside this project: check its name in the top bar.

## 2. Enable the YouTube Data API

1. Search bar at the top → type `YouTube Data API v3` → open it (Marketplace / API result).
2. **Enable**. After a few seconds you land on the API's page with a **Manage** button: that means
   it is on.

## 3. Configure the consent screen (Google Auth Platform)

This is the screen Google shows when you log in to Fealty.

1. Search bar → `Google Auth Platform` (formerly "OAuth consent screen") → **Get started**.
2. **App information:** App name `Fealty`, User support email: your email. **Next**.
3. **Audience:** **External**. **Next**.
4. **Contact information:** your email. **Next** → tick the user data policy → **Continue** →
   **Create**.
5. Left menu → **Branding**. Fill in these fields, then **Save** at the bottom:
   - Application home page: `https://oterocrrll.github.io/fealty/`
   - Application privacy policy link: `https://oterocrrll.github.io/fealty/privacy.html`
   - Application terms of service link (if asked): `https://oterocrrll.github.io/fealty/`
   - Authorized domains → **Add domain**: `oterocrrll.github.io`

   These are Fealty's public pages. They describe the software, so they are valid for your copy
   too: your data stays on your computer.
6. Left menu → **Audience** → **Publish app** → **Confirm**. "Publishing status" must say
   **In production**.
   - Why: in "Testing" mode Google ends the login every 7 days.
   - Google may say the app needs verification. **Don't submit it for verification**: it isn't
     needed for your own use. You will just see a warning when you log in (step 6).
   - If Google doesn't let you publish, Fealty still works: you will log in again about once a
     week, and the sidebar warns you a day before.

## 4. Create the OAuth client

1. Left menu → **Clients** → **Create client**.
2. Application type: **Web application**. Name: `Fealty local`.
3. **Authorised redirect URIs** → **Add URI** → paste exactly:

   ```
   http://127.0.0.1:8000/auth/callback
   ```

   (Fealty's Setup page shows this address with a **Copy** button. If you changed the port in
   `config.toml`, use the address the Setup page shows.)
4. **Create**. A window shows the **Client ID** and the **Client secret**. Keep it open for step 5.
   (If you close it, open the client again from **Clients**; you can add a new secret there.)

## 5. Paste the values into Fealty

1. Start Fealty (desktop shortcut, or `uv run fealty`) and open http://127.0.0.1:8000. The first
   time, it opens the **Setup page** by itself (the installer opens it for you).
2. Step 2 of the Setup page: paste the **Client ID** and the **Client secret** → **Save**.

Fealty writes them to the `.env` file in its folder, makes the key that encrypts your Google
login, and starts using them straight away. Never share `.env` or paste it into a chat.

## 6. Connect

1. Setup page, step 3 → **Connect with Google** → choose your account.
2. Warning "Google hasn't verified this app" → **Advanced** → **Go to Fealty (unsafe)**. It is
   your own app.
3. Allow "View your YouTube account" (read-only). You come back to Fealty, which starts reading
   your channels: the first full download takes a few minutes.
4. On the Setup page:
   - step 4 turns green when your subscriptions have been read;
   - if you published the app (step 3.6 here), press **My project is "In production"** in step 5,
     so the sidebar stops counting down 7 days. If you had connected while still in Testing, press
     **Disconnect** and **Connect with Google** once on the "Status & channels" page: logins given
     in Testing keep expiring.

## 7. API key for comments (optional)

The login above can only *read* your account, and Google doesn't let that permission read
comments (it would take one that can also edit and delete). Comments are public, so Fealty reads
them with a simple API key instead. The key gives no access to your account.

1. Google Cloud, same project → search bar → `Credentials` → **Create credentials** → **API key**.
2. Open the new key → **API restrictions** → **Restrict key** → tick only
   **YouTube Data API v3** → **Save**. (So the key can't be used for anything else.)
3. Copy the key → Fealty's Setup page, step 6 → paste it → **Save and test**. Fealty tries it with
   one cheap call and says whether it works, or what to change.

It uses the same free quota as the rest: about 1 unit per 20 comments. No billing account is
needed.

## Troubleshooting

The Setup page explains most problems. A few that only Google shows:

- **`redirect_uri_mismatch`** (on Google's page, while logging in): the redirect URI of step 4.3 is
  missing or different. It must be exactly the one the Setup page shows, and you must open Fealty
  at `127.0.0.1`, not `localhost`.
- **"Access blocked: Fealty has not completed the Google verification process"**: the app is in
  Testing and your account is not a test user. Publish it (step 3.6), or add your email under
  **Audience** → **Test users**.
- **"The Google connection stopped working"**: log in again. The log file `logs/fealty.log` has a
  line `google refresh token rejected` with the token's age; please report it.

## Without the Setup page

Everything the Setup page saves can also be written by hand in `.env` (see `.env.example`), and
Fealty must then be restarted.
