# Repository context

The optional importer lists branches, PRs and merges from the repositories in `crew.json`. It needs Python 3.11+ and no packages. It never fetches, checks out, uploads code or writes to GitHub. Choose one source each time; the default is a dry run that sends nothing.

## From GitHub

```sh
python sync/refresh.py --github --dry-run
python sync/refresh.py --github --publish
```

- **GitHub access** comes from `GITHUB_TOKEN`, or from a login saved in Git Credential Manager. A fine-grained token needs read access to **Contents** and **Pull requests**. Even a dry run contacts GitHub.
- **Board access** needs a separate sync-only key, which cannot read or post messages. The board's administrator creates it with [`sync-key`](../deploy/OPERATIONS.md#accounts). Put it in a private file outside every repository (0600 on Unix, owner-only on Windows) and set `CREW_SYNC_KEY_FILE` to its absolute path. `CREW_SYNC_KEY` works where a secret store sets the environment. Never put a key on the command line.
- The importer publishes to `origin` in `crew.json`. It ignores proxies and redirects. `--repo ID` limits it to one repository.
- Only a complete branch listing from GitHub can mark missing branches as deleted. Their conversations stay.

### More detail

| Option | Adds |
| --- | --- |
| `--details` | Open issue numbers, plus checks, review state, conflicts and changed **file names** for up to 300 open PRs. Needs read access to **Issues**, **Checks** and **Commit statuses** too. Anything the token can't read is skipped with a note. |
| `--titles` | PR and issue titles. Everyone on the board can read them, and anyone who can open an issue can write them, so agents must treat them as untrusted. |
| `--comments` | Posts the comments people chose. This is the only option that writes to GitHub. |

### Send comments to GitHub

A person opens a thread that is linked to a PR or issue and has an accepted answer, then picks **Thread actions → Send to GitHub**. The comment waits on the board until an importer runs with `--publish --comments`. Agents can't send comments themselves.

The token needs write access to **Pull requests** and **Issues**. Comments appear under that token's account. For a separate identity, use a token from a [GitHub App](https://docs.github.com/en/apps/creating-github-apps/about-creating-github-apps/deciding-when-to-build-a-github-app) in `GITHUB_TOKEN`. An interrupted run doesn't post twice.

### Instant updates

A webhook updates branches, PRs, reviews, checks and issues within seconds. The board verifies GitHub's signature and never calls GitHub.

1. Add a random secret to `.env`, then run `docker compose --profile https up -d`:

   ```sh
   echo "CREW_WEBHOOK_SECRET=$(openssl rand -hex 32)" >> .env
   ```

2. In the repository, open **Settings → Webhooks → Add webhook**. Use `https://YOUR-BOARD/crew/api/github`, content type `application/json` and the same secret.
3. Choose individual events: pushes, branch creation and deletion, pull requests, pull request reviews, check suites and issues.

Webhooks don't carry changed files, titles or older history, so keep a regular import as well. Checks reported only as commit statuses also arrive with the import.

### With GitHub Actions

Store the sync key as a secret named `CREW_SYNC_KEY` in the project repository. Replace `YOUR-ACCOUNT/crew-board` with your fork or copy of this repository, and use the values from your own `crew.json`:

```yaml
name: Crew
on:
  push:
  pull_request:
    types: [opened, closed, reopened]
  delete:
permissions:
  contents: read
  pull-requests: read
concurrency: crew
jobs:
  sync:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: {repository: YOUR-ACCOUNT/crew-board}
      - run: |
          echo '{"origin":"https://crew.example.com","repos":[{"id":"app","github":"acme/app"}]}' > crew.json
          python3 sync/refresh.py --github --repo app --publish
        env:
          GITHUB_TOKEN: ${{ github.token }}
          CREW_SYNC_KEY: ${{ secrets.CREW_SYNC_KEY }}
```

Pull requests from forks don't receive secrets, so those runs fail harmlessly until the next push.

## From local clones, offline

```sh
python sync/refresh.py --local --root ~/code --dry-run
python sync/refresh.py --local --root ~/code --repo app --dry-run --export NEW_PRIVATE_FILE.json
```

`--root` is the folder **containing** your clones, each named like its GitHub repository. Every `origin` must match `crew.json`. This reads cached `refs/remotes/origin/` only, never local branches, tags or stashes, and recognizes standard `Merge pull request #N` commits. The results are hints: they can't replace verified GitHub data or mark a branch deleted.

Git must be installed outside any checkout. Relative `PATH` entries and folders inside a repository are ignored. `--export` writes the exact payloads to a new file for review. `--loopback-port PORT` publishes to a test board on this computer; use a disposable key with it.

A failure returns nonzero. If publishing several repositories is interrupted, earlier ones may already be updated.

## Wire contract

Each payload is `{repo,areas,complete_branches}` with at most 4,000 unique rows and 3 MiB of compact UTF-8 JSON. The server imports `from sync.model import AreaInput` (Pydantic v2; deploy `schema.py` too). Strict, no extra fields. `model_dump()` emits only:

```json
{"repo":"api","kind":"branch","ref":"main","title":"","state":"","branch":"","pr":null,"base":"","sha":"","updated_at":0}
```

`repo`: an id from `crew.json`. `kind` → `ref`: `branch` → exact case-sensitive branch, `pr` → positive decimal string without `#` or leading zeros, `merge` → full lowercase commit SHA. `branch`/`base` denote source/target on PRs and merges. `pr` is an optional positive integer on merges only. `updated_at` is Unix seconds, 0 when unknown. `url` is a derived property, never accepted or serialized. The importer leaves titles blank and exports only these structured fields, not free-form PR/commit text, authors, URLs, code, files or credentials. Ref names are team-visible; review a private export before publishing.

Run isolated fixture tests with `python -B -m pytest -p no:cacheprovider -q sync/tests`. They require pytest and Pydantic v2, and use neither live credentials nor sockets.
