# Setting up your profile

A GitHub Action in your profile repository reads your commit history once a day and redraws the departures-board banner, a 3D contribution skyline and four stats cards in `cards/`. Your profile README shows them. No outside service is involved, so nothing breaks when a third-party site goes down.

## 1. Add the files to your profile repository

Your profile repository is the public one named exactly like your username (for example `octocat/octocat`). Copy everything from this kit into it, including the hidden `.github` folder, then push:

```bash
git add .
git commit -m "Update profile"
git push
```

The push starts the **Profile cards** workflow, which you can watch on the Actions tab. It takes a few minutes the first time. Then your profile shows the board and the cards, and they refresh every day.

No token is needed. By default the cards count your **public** repositories, using the workflow's built-in token.

## 2. Optional: include private repositories

To count private work too (still shown only as "Private repos (N)", never by name), give the workflow a personal token:

1. Open <https://github.com/settings/tokens/new?scopes=repo,read:user&description=profile%20cards>. This prefills a classic token with the `repo` and `read:user` scopes. Pick an expiry and generate it.
2. If an organisation uses SAML single sign-on, click **Configure SSO** next to the token and authorise it for that organisation.
3. In your profile repository, go to **Settings → Secrets and variables → Actions → New repository secret**. Name it `CARDS_TOKEN` and paste the token.
4. On the Actions tab, open **Profile cards** and choose **Run workflow**.

## Customising

Everything lives in `cards.toml`:

- `[profile]`: the name on the board, the line beside it and the departures rows. Each row has a flight code (up to 6 characters), a destination (26) and remarks (9). BOARDING shows in green, NEW ROUTE in yellow and ON TIME in white, or set `color` on a row.
- `[general]`: time range, lines changed vs. added, how private repositories appear, and which repositories, languages and paths to leave out.
- `[theme]`: `departures` (the default airport-signage look, which follows the viewer's light/dark setting) or one of the other themes, plus the font.
- `[cards.*]`: turn cards on or off, and change their titles, item counts and layout.

The banner, the two Azure scenes, the skyline and its plane are animated. Viewers who turn on "reduce motion" in their system settings see still versions.

The two scenes (`cards/flow.svg` and `cards/deploy.svg`) tell a fixed story rather than reading your GitHub data: a request passing through Front Door, a .NET API, Service Bus, Functions and PostgreSQL, and a Bicep template becoming running resources. To tell a different story, edit `FLOW_NODES`, `FLOW_STEPS`, `DEPLOY_CODE` and `DEPLOY_RESOURCES` near the end of `scripts/profile_cards.py`, or switch either scene off in `cards.toml`.

Push a change and the workflow redraws everything. To try a look locally with sample data (needs Python 3.11+):

```bash
python3 scripts/profile_cards.py --demo --theme dracula --out preview
```

## How the numbers are counted

- **Repositories:** the ones you own, plus every repository GitHub lists under your commit contributions for each year since you joined. Forks are skipped.
- **Your commits:** only your commits on each repository's default branch, matched the same way as your contribution graph. That means **every email you commit with must be added to your GitHub account** (Settings → Emails). Merge commits are skipped.
- **Lines of code:** git's per-file diff stats for those commits. Lock files, generated, minified and vendored files, and data or markup languages (JSON, YAML, Markdown, …) are left out. A single file change over 5,000 lines is ignored as probably generated.
- **Stars, pull requests and issues** are all-time totals. **Contributions** and **current streak** cover the past year.

## Privacy

- The cards show totals, language names and the names of public repositories only. Private repositories appear as one "Private repos (N)" row, and only if you add `CARDS_TOKEN`.
- The workflow logs are public on a public repository, so they never print private repository names.
- With `CARDS_TOKEN`, private repositories are cloned onto GitHub's runner for the duration of the job and deleted straight away. If your employer or a client doesn't allow that, leave the token out, or add those organisations to `exclude_repos` (for example `"client-org/*"`).

## Troubleshooting

| Symptom | Fix |
|---|---|
| Broken images on your profile | The workflow hasn't finished a successful run yet. Check the Actions tab. |
| "GitHub rejected the token (HTTP 401)" | Your `CARDS_TOKEN` expired. Create a new one and update the secret, or delete the secret to go back to public data. |
| Organisation repositories missing | They need `CARDS_TOKEN`, SSO authorisation for that organisation, and your work email on your GitHub account. |
| A repository was "skipped" | The log line gives the reason. Large repositories can be allowed by raising `max_repo_size_mb`. |
| The daily run stopped | GitHub pauses scheduled workflows in public repositories after 60 days without activity. Re-enable it on the Actions tab. |
| The profile still shows old cards | GitHub caches images for a few minutes. Reload the page. |

## Credits

The cards embed a subset of Barlow Semi Condensed, © 2017 The Barlow Project Authors, under the SIL Open Font License 1.1 (see `scripts/fonts/OFL.txt`).
