# Publishing `rangers` to PyPI and GitHub

The PyPI distribution `rangers` provides both `import ranger` and
`import rangers`. Publishing is a release operation — never run it from an
arbitrary working tree.

## One-time setup

1. Create or sign in to the PyPI account that will own
   [`rangers`](https://pypi.org/project/rangers/).
2. Create a scoped API token for `rangers` (the first release needs an
   account-wide token because the project does not exist yet).
3. Store the token in a password manager or CI secret, **never** in this
   repository, notebook, terminal history, or a wheel. The CI secret is
   `PYPI_TOKEN` — **configured on 2026-12-01**, which is what made the
   automated path below real instead of aspirational.

## How a release actually ships today

`.github/workflows/publish.yml` is the primary path: **pushing a `v*` tag
publishes the release.** The pipeline (read it before changing anything
here):

1. runs the full test matrix (Python 3.9–3.13 on `ubuntu-24.04`, pinned —
   26.04 dropped setup-python 3.9, issues #37/#57),
2. builds the wheel **and** the sdist (`python -m build`),
3. validates metadata and README rendering (`twine check --strict`),
4. smoke-tests the built wheel in a clean venv — importing it and
   checking both import versions against the tag,
5. uploads both artifacts with
   `TWINE_USERNAME=__token__` / `TWINE_PASSWORD: PYPI_TOKEN` and
   `--skip-existing`,
6. creates a [GitHub Release](https://github.com/AlexKay28/rangers/releases)
   for the existing tag with generated notes and a versioned PyPI link.

Only the final job receives repository write access. If that job fails after
the PyPI upload, rerun the failed job without moving the tag. A published
release keeps its existing notes. If a draft already exists, review and
publish it manually, then rerun the job to confirm publication.

History, stated honestly: the workflow has existed since 0.6.1, but until
the token was configured the runs died at the upload step — the `v0.8.0`,
`v0.8.1`, `v0.9.x` and `v0.10.0` tags ran the pipeline and published
nothing (PyPI went 0.7.1 → 0.11.0 with a gap). **`v0.11.0` (2026-12-01) is
the first fully tag-driven release**: wheel and sdist verified live on
pypi.org. Every `v*` tag publishes from now on.

## Manual path (pre-flight / fallback)

The stages below are the same ones the workflow runs; doing them by hand
first proves a version is releasable before the tag exists. Because the
upload step uses `--skip-existing`, a manual upload to PyPI makes the
later tag-driven upload a no-op for the same artifacts.

From a clean checkout on `main`:

```bash
python -m pip install --upgrade build twine
rm -rf build dist *.egg-info
python -m pytest -q
python -m build
python -m twine check --strict dist/*

# Review exactly what would be uploaded before continuing.
ls -lh dist/
python -m twine upload --repository testpypi dist/*
```

Install the TestPyPI wheel in a fresh environment and import it:

```bash
python -m venv /tmp/rangers-test
/tmp/rangers-test/bin/python -m pip install \
  --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple \
  rangers==<version>
/tmp/rangers-test/bin/python -c 'import ranger; print(ranger.__version__)'
```

Only after that succeeds, upload the **same artifacts** to production:

```bash
python -m twine upload dist/*
```

Then push the tag — the publish workflow re-verifies everything and its
`--skip-existing` upload leaves the already-published artifacts alone:

```bash
git tag -a v<version> -m "rangers <version>"
git push origin v<version>
```

Skipping the manual `twine upload` entirely is also fine: the tag push
alone builds and publishes (that is the primary path above).

PyPI versions are immutable. If anything is wrong after upload, publish a
new patch version; never try to overwrite the existing one.
