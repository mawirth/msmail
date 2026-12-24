# Release Checklist

The repository is public at [github.com/mawirth/msmail](https://github.com/mawirth/msmail).
Use this checklist when preparing subsequent releases.

## Before a Release

- Keep the MIT license in `LICENSE` and package metadata consistent.
- Review the full tree for private data:

  ```sh
  find . -maxdepth 5 -type f \( \
    -name '*.pem' -o -name '*.key' -o -name '*.p12' -o -name '*.pfx' -o \
    -name '*.cer' -o -name '*.crt' -o -name '*token*' -o -name '*.eml' \
  \)
  ```

- Run tests:

  ```sh
  .venv/bin/python -m pytest
  .venv/bin/python -m compileall -q src
  ```

- Compare the [draft guide](DRAFTS.md) and README examples with command help.
  Update the tagged installation example and remove any released features
  from the unreleased notice.
- Run the [manual smoke tests](DEVELOPMENT.md#manual-smoke-tests).
- Remove or keep intentionally any live smoke-test drafts in the mailbox.
- Install the release candidate and check that `msmail --version` matches
  the package version in `pyproject.toml`.
- Confirm historical/private reference material is not present in this
  repository.

## Versioning

Recommended scheme:

- `0.1.x`: early CLI releases; command names may still change.
- `0.2.x`: stabilized S/MIME and folder/search behavior.
- `1.0.0`: command-line and JSON output compatibility are treated as stable.

## Git Tags

Give each release a new version in `pyproject.toml`, date its changelog entry,
and create an annotated `vX.Y.Z` tag on that commit. Publish the release commit
and tag together. Check existing tags first; do not move an
already published release tag.

## Known Limitations

Check the [current limitations](../README.md#status) and
[open items](TODO.md) before publishing release notes.

## Changelog Template

```markdown
## X.Y.Z - YYYY-MM-DD

- User-visible fixes and changes.
- Any command-line or JSON compatibility changes.
```
