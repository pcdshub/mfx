#!/bin/bash
# Install git hooks in the deployed hutch-python clone that keep the checkout writable by the
# whole ps-mfx group after every pull / checkout / merge:
#   tracked files       -> add g+rw,o+r; executables in git (mode 100755, e.g. mfxpython) -> add a+rx
#   (only adds bits, never removes: mfxopr, not in ps-mfx, must always be able to run mfxpython)
#   tracked directories -> add g+rwxs,o+rx (setgid so new files inherit the group)
# A user can only chmod what they own, so each puller fixes the files and directories that
# their own pull created; errors on other people's files are ignored and never fail the pull.
#
# Usage (once, by anyone in ps-mfx, from the repo top):
#   cd /cds/group/pcds/pyps/apps/hutch-python/mfx && bash scripts/setup_mfx_perms_hook.sh
set -e
cd "$(git rev-parse --show-toplevel)"

cat > .git/hooks/post-merge <<'EOF'
#!/bin/bash
# Restore group permissions after git pull/merge/checkout (setup_mfx_perms_hook.sh)
cd "$(git rev-parse --show-toplevel)" || exit 0
umask 002
# only ADD permissions, never remove any: group read/write for every tracked file, read for all,
# and execute for all only where git records the file as executable (mode 100755: mfxpython,
# mfxenv, scripts), so mfxopr (not in ps-mfx) can always run mfxpython / mfx3.
git ls-files -z | xargs -0 -r chmod g+rw,o+r 2>/dev/null
git ls-files -s -z | awk -v RS='\0' -v ORS='\0' '$1=="100755"{sub(/^[^\t]*\t/,""); print}' \
  | xargs -0 -r chmod a+rx 2>/dev/null
git ls-tree -r -d -z --name-only HEAD | xargs -0 -r chmod g+rwxs,o+rx 2>/dev/null
exit 0
EOF
chmod +x .git/hooks/post-merge
cp .git/hooks/post-merge .git/hooks/post-checkout
cp .git/hooks/post-merge .git/hooks/post-rewrite
git config core.fileMode false      # git does not report the chmod as a change
git config core.sharedRepository group   # .git objects and refs group-writable

# fix what the current user owns right now
.git/hooks/post-merge
echo "hooks installed: post-merge, post-checkout, post-rewrite (adds group rw, exec for git executables, dirs group-writable)"
echo "directories not yet group-writable (their owner must run this script or chmod g+w):"
git ls-tree -r -d --name-only HEAD | while read -r d; do [ -w "$d" ] || ls -ld "$d"; done
