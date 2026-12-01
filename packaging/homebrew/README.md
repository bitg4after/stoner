# Release stoner through the Homebrew tap

Keep the formula in `bitg4after/homebrew-tap` at `Formula/stoner.rb`. The template in this directory points to a versioned GitHub Release asset. Homebrew verifies its SHA-256 and installs the wheel into its own virtual environment.

1. Ensure the release commit's version in `pyproject.toml` matches the release tag (for example `v0.1.1`).
2. With Python 3.12+ and uv available, run `packaging/homebrew/build-release.sh v0.1.1 <existing-output-directory>`. The builder uses the tagged source and prints the archive's SHA-256. A commit SHA can be used to build a preview of an unpublished release.
3. Attach `stoner-0.1.1-homebrew.tar.gz` to the corresponding GitHub Release. Download it from the release URL and verify that its SHA-256 matches the completed build.
4. Substitute the version (without `v`) and the verified SHA-256 for `@VERSION@` and `@SHA256@` in `stoner.rb.in`. Save it as the tap's `Formula/stoner.rb`.
5. Run `brew fetch --force bitg4after/tap/stoner`, `brew install --build-from-source bitg4after/tap/stoner` and `brew test bitg4after/tap/stoner` in an isolated Homebrew environment. For an existing tap version, also perform `brew upgrade bitg4after/tap/stoner` and check that setup's existing hook command, MCP command and skill link still resolve after cleanup. Run these checks before publishing the tap change.

Start with the Python implementations in the formula. The release asset also includes the skill, tutorial, documentation and practice data builder. `stoner setup` is the step that changes agent integration settings.

Homebrew references: [Python formulae](https://docs.brew.sh/Language-Specific-Formulae#python), [tap maintenance](https://docs.brew.sh/How-to-Create-and-Maintain-a-Tap), [tap trust](https://docs.brew.sh/Tap-Trust).
