#!/bin/bash
# Install git hooks that reset tracked files to 774 after pull/checkout.
# Run on a host where /reg/g/pcds is mounted.
set -e
#cd /reg/g/pcds/pyps/apps/hutch-python/mfx/mfx
cat > .git/hooks/post-merge <<'EOF'
#!/bin/bash
# Restore permissions after git pull/merge
cd "$(git rev-parse --show-toplevel)"
git ls-files -z | xargs -0 chmod 774
EOF
chmod +x .git/hooks/post-merge
cp .git/hooks/post-merge .git/hooks/post-checkout
git config core.fileMode false   # so git doesn't report the chmod as a change
