# Verify note creation and search

This example adapts the [pinned pstack create-note feature map](https://github.com/cursor/plugins/blob/41e400932eca14f289e7db717a70455256b6d388/pstack/skills/create-verification-skill/references/feature-map-example/create-note.md) to iBoard's project verification command. The target is the small Notes application in `app/`. It has a browser UI and a JSON CLI sharing a disposable file store. The check exercises sequential creation and cancellation on this sample.

| Entry point | Action and observation |
| --- | --- |
| **New note** button | Open a blank editor with focus on Title, enter a padded title and body, save, check the status and reopen the note from All notes. Read both fields and check the trimmed title. |
| **n** keyboard shortcut | Press **n** with the toolbar focused to open the editor. Press **n** inside the body to enter a character. Cancel the draft. Inspect the visible list and compare every stored row to the list captured before cancellation. |
| **CLI** | Create a second note in a separate Node process. Reload the browser, reopen both notes and check their titles and bodies. Capture the final list as an accessibility snapshot and a PNG. |

## Run the sample

From the iBoard repository root, use a locally cached Linux image with Node and Chromium, and a local copy of the `playwright-core` package compatible with the browser. Set these variables in the shell:

- `BROWSER_BASE` is the local image tag. The recorded run used `mcr.microsoft.com/playwright:v1.64.1-noble`.
- `CHROMIUM_PATH` is the executable **inside that image**. The recorded ARM64 run used `/ms-playwright/chromium-1248/chrome-linux-arm64/chrome`.
- `PLAYWRIGHT_CORE_DIR` is the host directory containing that package's `package.json`. The recorded run used version 1.63.0.

Create a separate temporary Git repository for the application. Keeping the verifier outside the candidate makes it possible to exercise the same check against two product revisions.

```sh
set -eu
: "${BROWSER_BASE:?}" "${CHROMIUM_PATH:?}" "${PLAYWRIGHT_CORE_DIR:?}"
example="$PWD/examples/notes-create"
run=$(mktemp -d)
repo="$run/app"
context="$run/context"
mkdir -p "$repo" "$context/app"
cp "$example"/app/* "$repo/"
git -C "$repo" init -q
git -C "$repo" add -- .
git -C "$repo" -c user.name=Fixture -c user.email=fixture@example.invalid commit -qm 'Capture the Notes sample'
revision=$(git -C "$repo" rev-parse HEAD)
git -C "$repo" archive "$revision" | tar -x -C "$context/app"
printf '%s\n' "$revision" > "$context/revision.txt"
cp "$example/Dockerfile" "$context/"
cp -RL "$PLAYWRIGHT_CORE_DIR" "$context/playwright-core"
chmod -R a+rX "$context/playwright-core"
image="iboard-notes-example:$revision"
docker image inspect "$BROWSER_BASE" >/dev/null
docker build --pull=false --network=none --build-arg BROWSER_BASE="$BROWSER_BASE" \
  --build-arg CHROMIUM_PATH="$CHROMIUM_PATH" -t "$image" "$context"

python3 -m workbench.project_verify create --repo "$repo" --revision "$revision" \
  --manifest "$example/contract.json" --helpers "$example/helpers" \
  --image "$image" --journey create-note --out "$run/proof" --memory-mb 512
```

The doctor checks a fresh data directory. The journey uses a new container with external networking disabled, starts the server on loopback, compares its served commit to the sandbox input, and drives Chromium against it. The runner checks tracked source bytes in the image. On success, `proof/result.json` records the revision, image ID, report hashes and cleanup results. `proof/create-note.json` includes the reopened values and accessibility snapshot, `proof/create-note.png` shows the list, and `proof/verify-notes-example/` contains the verified bundle. The helper closes the browser, terminates the server and removes its scratch data. After inspecting the evidence, remove the example image with `docker image rm "$image"`; the proof stays in `$run`.

## Check that a regression is caught

In a **second scratch revision** of the application, change the editor's Cancel handler so it POSTs the draft to `/notes` before returning to the list. Commit the changed product, rebuild the image for that revision, and run the **same** external helper and manifest into a fresh output directory. The doctor should pass. The journey should report `Cancel left the discarded note in the list` and the result should be `blocked`. This control tests whether the check detects a real unwanted write even though the editor successfully returns to All notes.

The [recorded results](evidence/runs.json) and [final browser screenshot](evidence/create-note.png) come from the positive run and the Cancel regression control. The JSON contains the original report hashes, both product revisions and the matching helper digest for comparison.

## Verify search

Use the same example image, repository and variables as above. This journey follows the [pinned search feature map](https://github.com/cursor/plugins/blob/41e400932eca14f289e7db717a70455256b6d388/pstack/skills/create-verification-skill/references/feature-map-example/search.md).

```sh
python3 -m workbench.project_verify create --repo "$repo" --revision "$revision" \
  --manifest "$example/contract.json" --helpers "$example/helpers" \
  --image "$image" --journey search --out "$run/search-proof" --memory-mb 768
```

The browser opens search from the toolbar and keyboard, finds a note by its title and its body, checks archived results on request, and opens a matching note. Clearing the query restores recent notes. A missing term produces an empty result; taking the disposable store offline makes the service unavailable. The CLI checks the same stored data. The verifier restores the store and checks that searching has preserved the notes.

A useful negative control is a separate product revision that searches only titles. The original title check still passes. A query for `budget` must fail to find the note titled `Quarterly plan`, whose **body** contains `Draft budget`. The unchanged verifier must block that candidate. [Run records](evidence/search-runs.json) · [Result screenshot](evidence/search.png) · [Accessibility snapshot](evidence/search.aria.txt)
