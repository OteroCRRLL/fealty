# Google Cloud setup (one time, ~15 minutes, free)

Fealty needs an OAuth client so it can read your YouTube subscriptions. **Do not add a billing account**: without one, Google cannot charge anything.

Menu names may differ slightly; Google renames things from time to time.

## 1. Create the project

1. Open https://console.cloud.google.com and sign in with the Google account you use on YouTube. Accept the terms if asked.
2. Top bar → project selector → **New project**. Name: `fealty`. Organisation: none. **Create**, then select it.

## 2. Enable the YouTube Data API

1. Search bar → **YouTube Data API v3** → **Enable**.

## 3. Configure the consent screen (Google Auth Platform)

1. Search bar → **Google Auth Platform** (formerly "OAuth consent screen") → **Get started**.
2. App name: `Fealty`. User support email: your email. **Next**.
3. Audience: **External**. **Next**.
4. Contact email: your email. **Next** → accept the policy → **Create**.
5. Left menu → **Branding**. Fill in, then **Save**:
   - Application home page: `https://oterocrrll.github.io/fealty/`
   - Application privacy policy link: `https://oterocrrll.github.io/fealty/privacy.html`
   - Application terms of service link (if asked): `https://oterocrrll.github.io/fealty/`
   - Authorized domains: `oterocrrll.github.io`

   These are Fealty's public pages. They describe the software, so they are valid for your copy too:
   your data stays on your computer.
6. Left menu → **Audience** → **Publish app** → confirm. The status must become **In production**.
   - Why: in "Testing" mode, Google expires the login after 7 days.
   - If you already connected Fealty while in Testing, press **Disconnect** and **Connect with Google** once
     on the "Status & channels" page: logins given in Testing keep expiring.
   - In `.env` (step 5), add `FEALTY_GOOGLE__TESTING_TOKEN_DAYS=0`, so the sidebar doesn't count down 7 days.
   - Google will say the app is not verified. That is expected for a personal app: you will see a warning when logging in (step 6).
   - Do **not** submit the app for verification.

## 4. Create the OAuth client

1. Left menu → **Clients** → **Create client**.
2. Application type: **Web application**. Name: `Fealty local`.
3. **Authorised redirect URIs** → **Add URI**: `http://127.0.0.1:8000/auth/callback` (exactly like this).
4. **Create**. Copy the **Client ID** and the **Client secret**. Google only shows the secret in full now; you can create a new one later if you lose it.

## 5. Put the values in `.env`

Open `.env` in the project folder (with Notepad, for example) and fill in:

```
FEALTY_GOOGLE__CLIENT_ID=<the Client ID>
FEALTY_GOOGLE__CLIENT_SECRET=<the Client secret>
```

`FEALTY_GOOGLE__TOKEN_KEY` encrypts your stored Google login. If it is empty, generate one:

```
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Once set, don't change it: if it changes, you will just have to log in again. Never share `.env` or paste it into a chat.

## 6. Connect

1. Start the app (`uv run fealty`) and open http://127.0.0.1:8000.
2. **Connect with Google** → choose your account.
3. Warning "Google hasn't verified this app" → **Advanced** → **Go to Fealty (unsafe)**. It is your own app.
4. Allow "View your YouTube account". You come back to Fealty, and your channels appear after a few seconds (reload the page).

## 7. API key for comments (optional)

The login above can only read with "View your YouTube account", and Google doesn't let that permission read comments (it would take one that can also edit and delete). Comments are public, so Fealty reads them with a simple API key instead. The key gives no access to your account.

1. Google Cloud console, same project → **APIs & Services** → **Credentials** → **Create credentials** → **API key**.
2. Click the new key → **API restrictions** → **Restrict key** → tick only **YouTube Data API v3** → **Save**. (So the key can't be used for anything else.)
3. Add it to `.env` and restart Fealty:

```
FEALTY_GOOGLE__API_KEY=<the key>
```

It uses the same free quota as the rest: about 1 unit per 20 comments. No billing account is needed.

## Troubleshooting

- `redirect_uri_mismatch`: the URI in step 4.3 must be exactly `http://127.0.0.1:8000/auth/callback`, and you must open the app at `127.0.0.1`, not `localhost`.
- "The Google connection stopped working": log in again. The log file `logs/fealty.log` has a line `google refresh token rejected` with the token's age; please report it.
