# Publishing a release

Users get an update notice only for **published GitHub releases**, not for every push to `main`.
New installs also take the latest release (or `main` while none exists).

1. Make sure `main` is ready: tests and linter pass, and you tried it yourself.
2. Raise the version in `pyproject.toml` (`version = "0.2.0"`), then run `uv lock` so `uv.lock`
   matches. Commit and push.
3. Tag and publish (the tag must be `v` + the same version):

   ```
   git tag v0.2.0
   git push origin v0.2.0
   uv run python scripts/build_release.py 0.2.0
   gh release create v0.2.0 fealty.zip --title "Fealty 0.2.0" --notes "What changed, in a few lines."
   ```

   `fealty.zip` (the code of the tag **plus `shared-client.toml`**) is what the installer downloads:
   attaching it is what makes GitHub count installs. Delete the local `fealty.zip` afterwards.

   `shared-client.toml` holds Fealty's shared Google client (the one-click "Connect with Google").
   It is git-ignored and must never be committed: GitHub's push protection refuses it and would
   report it to Google, which might disable it for every user. Keep it next to `config.toml` on the
   PC that builds releases (a copy in your password manager is a good idea); the script refuses to
   build without it. If it's lost: Google Cloud (Fealty's Gmail) → Clients → Fealty desktop → add a
   new secret.

## How many downloads

GitHub counts downloads of `fealty.zip` per release: new installs plus updates made with the
installer (the Update button of 0.2.0 still uses GitHub's source ZIP, which isn't counted). It's
only a number: nothing about who downloaded. To see it:

```
gh api repos/OteroCRRLL/fealty/releases --jq '.[] | "\(.tag_name): \(.assets[0].download_count // 0)"'
```

or open https://api.github.com/repos/OteroCRRLL/fealty/releases and look for `download_count`.
For visits and where people come from: GitHub → the repository → **Insights** → **Traffic** (last
14 days).

Versions are `MAJOR.MINOR.PATCH` numbers. Tags with anything else (`v0.2.0-beta`) are ignored by
the update check, and so are GitHub pre-releases and drafts.

A release can't be taken back from users who already updated: if it is broken, publish a fixed
one with a higher number.
