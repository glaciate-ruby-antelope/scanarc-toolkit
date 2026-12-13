#!/bin/bash
# Run tools/check_private.py before every commit in this clone (hooks are not
# shared by git, so run this once per computer after cloning).
set -e
cd "$(git rev-parse --show-toplevel)"
cat > .git/hooks/pre-commit <<'HOOK'
#!/bin/bash
exec python3 -I tools/check_private.py --staged
HOOK
chmod +x .git/hooks/pre-commit
echo "Installed: personal-data check runs before every commit."
