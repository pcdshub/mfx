#!/bin/bash
# Install git hooks in the deployed hutch-python clone that keep the checkout writable by the
# whole ps-mfx group after every pull / checkout / merge:
#   tracked files       -> 775  (rwxrwxr-x: mfxopr, not in ps-mfx, must run mfxpython)
#   tracked directories -> 2775 (rwxrwsr-x, setgid so new files inherit the group)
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
git ls-files -z | xargs -0 -r chmod 775 2>/dev/null
git ls-tree -r -d -z --name-only HEAD | xargs -0 -r chmod 2775 2>/dev/null
exit 0
EOF
chmod +x .git/hooks/post-merge
cp .git/hooks/post-merge .git/hooks/post-checkout
cp .git/hooks/post-merge .git/hooks/post-rewrite
git config core.fileMode false      # git does not report the chmod as a change
git config core.sharedRepository group   # .git objects and refs group-writable

# fix what the current user owns right now
.git/hooks/post-merge
echo "hooks installed: post-merge, post-checkout, post-rewrite (files 775, dirs 2775)"
echo "directories not yet group-writable (their owner must run this script or chmod g+w):"
git ls-tree -r -d --name-only HEAD | while read -r d; do [ -w "$d" ] || ls -ld "$d"; done
