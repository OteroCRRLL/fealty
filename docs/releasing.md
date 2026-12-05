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
   gh release create v0.2.0 --title "Fealty 0.2.0" --notes "What changed, in a few lines."
   ```

Versions are `MAJOR.MINOR.PATCH` numbers. Tags with anything else (`v0.2.0-beta`) are ignored by
the update check, and so are GitHub pre-releases and drafts.

A release can't be taken back from users who already updated: if it is broken, publish a fixed
one with a higher number.
