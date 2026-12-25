# Security

- **Reading is public, writing is the owner's.** The site and its API answer anyone's reads. Asking or withdrawing
  a question needs the owner's session: a sign-in with the owner access code (only its scrypt hash is committed, in
  `configs/owner_access_code.json`) or with the owner's GitHub account.
- **The API only answers the site.** In the cloud every call must carry the shared secret the site's proxy adds
  (`FORECASTLAB_INTERNAL_SECRET`); a direct call is refused. Writes also need the CSRF token and the site's origin.
- **Sessions are opaque.** The cookie holds a random token; the database stores only its hash.
- **No secret is committed or logged.** Keys live in GitHub Actions secrets and Vercel's environment. The release
  script logs Vercel's status and error code, never an environment value.
- **Forecasters never see market prices.** Research drops prediction-market sites and any sentence that quotes odds
  (`forecastlab/research.py`), and Codex receives only the blind packet. The historical audit script applies to older runs.
- **This repository is public.** Only the owner's branches are released: the release workflow runs on pushes to the
  base branch by the owner's account.
