# Setting up your profile cards

A GitHub Action in your profile repository reads your commit history once a day and redraws four SVG cards in `cards/`. Your profile README shows them. No outside service is involved, so nothing can break when a third-party site goes down.

## 1. Create your profile repository

Create a **public** repository named exactly like your username (for example `octocat/octocat`). GitHub shows its `README.md` on your profile page. If you already have one, add these files to it and merge your existing README text with the cards block.

## 2. Create a token

The workflow's built-in token can only see this one repository, so the cards need a token that acts as you.

**Classic token (simplest: covers your repositories and your organisations' repositories)**

1. Open <https://github.com/settings/tokens> and choose **Generate new token (classic)**.
2. Note: `profile cards`. Expiration: up to a year, then set yourself a reminder to renew it.
3. Scopes:
   - `repo` and `read:user` to include private repositories
   - only `read:user` for public work only (then also set `include_private = false` in `cards.toml`)
4. If an organisation uses SAML single sign-on, click **Configure SSO** next to the new token and authorise it for that organisation.

A fine-grained token also works for repositories under your own account. Set Repository access to **All repositories**, and set **Contents** and **Metadata** to Read-only. Organisation repositories need that organisation to allow and approve fine-grained tokens.

## 3. Save the token as a secret

In this repository, go to **Settings → Secrets and variables → Actions → New repository secret**:

- Name: `CARDS_TOKEN`
- Secret: the token

## 4. Add these files

Using git:

```bash
git clone https://github.com/<your-username>/<your-username>.git
cd <your-username>
# copy everything from this kit in, including the hidden .github folder
git add .
git commit -m "Add profile cards"
git push
```

If you use the website's **Add file → Upload files** instead, note that the `.github` folder is hidden by default. In macOS Finder, Cmd+Shift+. shows it. You can also create `.github/workflows/profile-cards.yml` with **Add file → Create new file** and paste its contents in.

Pushing these files starts the first run automatically.

## 5. Check the first run

Open the **Actions** tab and watch **Profile cards**. If GitHub asks you to enable workflows, do that, then choose **Run workflow**. The first run takes a few minutes because it clones every repository you've committed to. When it finishes, `cards/` holds the four SVGs and your profile shows them.

After that, it runs every day, and again whenever you push a change to `cards.toml`.

## Customising

Everything lives in `cards.toml`: time range, lines changed vs. added, theme, how private repositories appear, what to exclude, and each card's title, item count and layout. Push a change and the cards redraw.

To try a look locally with sample data (no token needed):

```bash
python3 scripts/profile_cards.py --demo --theme dracula --out preview
```

With your real data, set `CARDS_TOKEN` in your shell and drop `--demo`. Needs Python 3.11+ and git.

## How the numbers are counted

- **Repositories:** the ones you own, plus every repository GitHub lists under your commit contributions for each year since you joined. Forks are skipped.
- **Your commits:** only your commits on each repository's default branch, matched the same way as your contribution graph. That means **every email you commit with must be added to your GitHub account** (Settings → Emails). Merge commits are skipped.
- **Lines of code:** git's per-file diff stats for those commits. Lock files, generated, minified and vendored files, and data or markup languages (JSON, YAML, Markdown, …) are left out. A single file change over 5,000 lines is ignored as probably generated.
- **Stars, pull requests and issues** are all-time totals. **Contributions** and **current streak** cover the past year.

## Privacy

- The cards show totals, language names and the names of **public** repositories only. Private repositories appear as one "Private repos (N)" row unless you set `private_repos = "show"`.
- The workflow logs are public on a public repository, so they never print private repository names.
- Private repositories are cloned onto GitHub's runner for the duration of the job and deleted straight away. Nothing from them is stored in this repository or in any cache. If your employer or a client doesn't allow copying their code anywhere, even temporarily, set `include_private = false` or add those organisations to `exclude_repos` (for example `"client-org/*"`).

## Troubleshooting

| Symptom | Fix |
|---|---|
| "No token found" | The `CARDS_TOKEN` secret is missing or misspelled. |
| "GitHub rejected the token (HTTP 401)" | The token expired. Create a new one and update the secret. |
| Organisation repositories missing | Authorise the token for SSO (step 2), check that the organisation allows classic tokens, and make sure your work email is on your GitHub account. |
| A repository was "skipped" | The log line gives the reason. Large repositories can be allowed by raising `max_repo_size_mb`. |
| The daily run stopped | GitHub pauses scheduled workflows in public repositories after 60 days without activity. Re-enable it on the Actions tab. |
| Profile still shows old cards | GitHub caches images for a few minutes. Reload the page. |
