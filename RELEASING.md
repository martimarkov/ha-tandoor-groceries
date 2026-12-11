# Releasing

How a release of Tandoor Groceries is made, what GitHub checks on every push, and how to run
those checks on the Mac before pushing.

## The checks GitHub runs

Three workflows in `.github/workflows/`. Each runs on every push, on every pull request, and
daily at 00:00 UTC (so a change in Home Assistant's or HACS's rules shows up without a push):

| Workflow | Name on GitHub | What it checks |
|---|---|---|
| `hassfest.yaml` | Validate with hassfest | hassfest, Home Assistant's own checker for integrations: `manifest.json`, `strings.json` and translations, `services.yaml`, icons, the brand images, the config flow. |
| `validate.yaml` | Validate with HACS | HACS's checker for repositories it can install: `hacs.json`, the manifest, the brand icon, a README, and the GitHub settings listed below. |
| `tests.yaml` | Tests | The offline tests: `uv run pytest` on Python 3.14, with only the `dev` group installed. The live tests are left out, as they are locally (`addopts` in `pyproject.toml`). |

## Before the HACS check can pass

HACS reads part of its check from GitHub's API rather than from the files, so these are set
on the repository `martimarkov/ha-tandoor-groceries` itself:

- **Public.** HACS can't read a private repository.
- **Not archived.**
- **A description**, for example the one in `pyproject.toml`: "Home Assistant custom
  integration: Tandoor's shopping list as one line per food, minus the Pantry".
- **Topics** `home-assistant`, `hacs` and `tandoor`. HACS ignores generic topics such as
  `home-assistant` and `hacs` when it checks, so `tandoor` is the one that makes the check
  pass: keep at least one topic that isn't generic.
- **Issues enabled.** The manifest's `issue_tracker` points there.
- **A licence GitHub recognises as MIT.** GitHub reads `LICENSE`, which holds only the MIT
  text for this repository. FragForward's notice for `shopping/format.py` is in
  `LICENSES/FragForward-ha-tandoor.txt`; keep it there rather than in `LICENSE`, or GitHub
  may no longer recognise the licence.

Once the repository exists, the settings can be made in one command:

```sh
gh repo edit martimarkov/ha-tandoor-groceries \
  --visibility public --accept-visibility-change-consequences \
  --description "Home Assistant custom integration: Tandoor's shopping list as one line per food, minus the Pantry" \
  --add-topic home-assistant --add-topic hacs --add-topic tandoor \
  --enable-issues
```

After changing a setting, re-run the failed "Validate with HACS" job from the Actions tab;
it reads the settings again.

The rest of the HACS check is in the files and already passes (see "HACS" under "Running the
checks locally").

## Versions and tags

- The version lives in `custom_components/tandoor_groceries/manifest.json` (`"version"`).
  Home Assistant reads it there.
- Each release is a git tag `v` + that version: manifest `0.2.0` is tag `v0.2.0`. The two
  must always match, because HACS offers the tag and Home Assistant then shows the manifest's
  version.
- `pyproject.toml` also has a version. Nothing reads it (the project isn't a package), but
  keep it the same so the two don't confuse anyone.

To release:

1. Set the new version in `manifest.json` and `pyproject.toml`, and commit.
2. Run the checks below, push, and wait until all three workflows are green on `main`.
3. Check that the version and the tag will match:
   ```sh
   jq -r .version custom_components/tandoor_groceries/manifest.json
   ```
4. Tag and push the tag:
   ```sh
   git tag -a v0.2.0 -m "Tandoor Groceries 0.2.0"
   git push origin v0.2.0
   ```
5. Make a GitHub release from the tag (`gh release create v0.2.0 --generate-notes`). HACS
   shows releases as updates in Home Assistant.

## Running the checks locally

Run these from the repository's root.

### Workflows: actionlint

actionlint checks the workflow files themselves (syntax, action inputs, and the shell in
`run:` steps through shellcheck, if it is installed: `brew install shellcheck`).

```sh
uvx --from actionlint-py actionlint
```

No output means no problems.

### hassfest

hassfest runs from Home Assistant's Docker image, which is built for Intel (amd64) only. On an
Apple Silicon Mac, `--platform linux/amd64` lets Docker run it under emulation; a run takes
about ten seconds.

```sh
docker pull --platform linux/amd64 ghcr.io/home-assistant/hassfest
docker run --rm --platform linux/amd64 -v "$PWD":/github/workspace:ro ghcr.io/home-assistant/hassfest
```

Pull again before each run to get the current rules. It ends with `Invalid integrations: 0`
when all is well; otherwise it lists each error with the file and the key.

### Tests

The same two steps as the workflow:

```sh
uv sync --locked --no-default-groups --group dev
uv run --no-sync pytest
```

`--locked` fails if `uv.lock` doesn't match `pyproject.toml`, as it would on GitHub. To be
sure nothing that isn't committed is helping, run them in a fresh clone:

```sh
dir="$(mktemp -d)"
git clone --branch "$(git branch --show-current)" . "$dir"
cd "$dir" && uv sync --locked --no-default-groups --group dev && uv run --no-sync pytest
```

In the working copy itself, the first step removes the `dev-ha` packages if they were
installed; `scripts/dev-ha.sh` installs them again when it starts. The live tests
(`uv run pytest -m live`) need the local test Tandoor and never run on GitHub; see the README.

### HACS

The HACS check can't run locally, because it reads the repository through GitHub's API. Its
rules that only depend on the files can be checked by hand:

- `hacs.json` has `name`, and no keys other than `content_in_root`, `country`, `filename`,
  `hacs`, `hide_default_branch`, `homeassistant`, `persistent_directory`, `render_readme` and
  `zip_release`. `country` is a country code HACS knows (`GB`).
- `manifest.json` has `domain` (the same as its folder name), `name`, `version` (a version
  number), `documentation` and `issue_tracker` (both full URLs), and `codeowners` (a list).
- `custom_components/tandoor_groceries/brand/icon.png` exists (256×256; `icon@2x.png` is
  512×512). Check the sizes with `sips -g pixelWidth -g pixelHeight` on each file.
- `README.md` is at the root.

HACS also warns, without failing, when the manifest has no `categories`.
