# Releasing `ltx` to `apt` and `pacman`

This repository builds and publishes both a Debian/Ubuntu **APT** repository and
an Arch Linux **pacman** repository automatically via
`.github/workflows/release.yml` whenever a version tag (`vX.Y.Z`) is pushed.

## One-time setup

### 1. Enable GitHub Pages (GitHub Actions source)

In **GitHub → Settings → Pages**, set **Build and deployment → Source** to
**GitHub Actions** (or via CLI):

```sh
gh api -X POST repos/BrandonKenjii/ltx/pages -f build_type=workflow
gh api -X POST repos/BrandonKenjii/ltx/environments/github-pages/deployment-branch-policies \
  -f name='v*' -f type='tag'
```

After the first release workflow finishes, both repositories are live at:

- APT: `https://brandonkenjii.github.io/ltx/apt`
- Pacman: `https://brandonkenjii.github.io/ltx/pacman/any`

### 2. Add a GPG signing key (recommended for `apt` and `pacman`)

Modern `apt` expects signed `InRelease` / `Release.gpg` metadata. Generate a
dedicated signing key and store it as a GitHub Actions secret:

```sh
gpg --batch --passphrase '' --quick-generate-key \
  "ltx Package Signing Key <tangbrandonk@gmail.com>" rsa4096 sign never

KEY_FPR=$(gpg --list-secret-keys --with-colons "ltx Package Signing Key" \
  | awk -F: '/^fpr:/ { print $10; exit }')

gpg --armor --export-secret-keys "$KEY_FPR" | gh secret set GPG_PRIVATE_KEY
# If you set a passphrase on the key, also run:
# gh secret set GPG_PASSPHRASE
```

When `GPG_PRIVATE_KEY` is set, the release workflow automatically exports
`apt/ltx.gpg`, `apt/ltx.asc`, and `pacman/ltx.asc`, signs the APT `Release`
files (`Release.gpg` + `InRelease`), and signs the Arch `.pkg.tar.zst` and
`ltx.db.tar.gz` database.

### 3. (Optional) Publish to the AUR (`yay -S ltx` / `paru -S ltx`)

1. Create an AUR account at <https://aur.archlinux.org> and upload an SSH public
   key.
2. Seed the AUR repositories once (`ltx` and optionally `ltx-git`):

   ```sh
   # Stable release package (after pushing tag v0.1.0):
   git clone ssh://aur@aur.archlinux.org/ltx.git /tmp/aur-ltx
   cp packaging/aur/ltx/PKGBUILD /tmp/aur-ltx/
   cd /tmp/aur-ltx
   updpkgsums
   makepkg --printsrcinfo > .SRCINFO
   git add PKGBUILD .SRCINFO
   git commit -m "Initial upload: ltx 0.1.0"
   git push -u origin master

   # Git tracking package:
   git clone ssh://aur@aur.archlinux.org/ltx-git.git /tmp/aur-ltx-git
   cp packaging/aur/ltx-git/PKGBUILD packaging/aur/ltx-git/.SRCINFO /tmp/aur-ltx-git/
   cd /tmp/aur-ltx-git
   git add PKGBUILD .SRCINFO
   git commit -m "Initial upload: ltx-git"
   git push -u origin master
   ```

3. To auto-update `aur/ltx` on future tags, store your AUR SSH private key in
   GitHub Actions:

   ```sh
   gh secret set AUR_SSH_PRIVATE_KEY < ~/.ssh/aur_ed25519
   ```

## Cutting a release

1. Update the version in:
   - `tools/ltx-render/ltx_render/__init__.py`, `tools/ltx/ltx_cli/__init__.py`, and `tools/tikz/ltx_tikz/__init__.py` (`__version__`)
   - `debian/changelog` (new top entry `ltx (X.Y.Z-1) unstable; urgency=medium`)
   - `packaging/aur/ltx/PKGBUILD` (`pkgver`), `packaging/ltx.1`, and `packaging/ltx-render.1` headers
2. Commit, tag, and push:

   ```sh
   git commit -m "release: v0.1.0"
   git tag -a v0.1.0 -m "v0.1.0"
   git push origin main v0.1.0
   ```

3. The `Release & Publish APT/Pacman Repos` workflow will build `ltx_X.Y.Z-1_all.deb`
   and `ltx-X.Y.Z-1-any.pkg.tar.zst`, create the GitHub Release, deploy the
   updated APT and pacman repositories to GitHub Pages, and (if configured) push
   the updated `PKGBUILD`/`.SRCINFO` to the AUR.
